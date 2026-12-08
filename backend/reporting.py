"""Reporting: P&L, balance sheet and report endpoints."""
import json
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

import analytics
import audit
from agents import explain
from database import get_db
from models import User, LedgerEntry, Payment, FinancialReport, Budget, OpeningBalance
from security import FO, ADMIN, AUDITOR, require

router = APIRouter()


def post_bank_credit(db: Session, bank_txn):
    """Money received in the bank is posted to the ledger as revenue. The caller commits."""
    if bank_txn.amount <= 0:
        return
    db.add(LedgerEntry(entry_date=bank_txn.transaction_date or date.today(), entry_type="revenue",
                       category="bank_receipt", amount=bank_txn.amount, source=f"bank:{bank_txn.id}"))


def summary_text(pnl: dict, fc: dict) -> str:
    verdict = "profit" if pnl["net_profit"] >= 0 else "loss"
    txt = (f"For this period revenue was PKR {pnl['revenue']:,.0f} and expenses were PKR "
           f"{pnl['expenses']:,.0f}, giving a net {verdict} of PKR {abs(pnl['net_profit']):,.0f}.")
    if fc["values"]:
        txt += (f" Forecast ({fc['method']}) for the next month: PKR {fc['values'][0]:,.0f} net cash flow."
                f" {fc['note']}")
    text, _ = explain("Write a short management summary of these figures: " + txt, txt)
    return text


# =============================================================== REPORTS & FORECAST (UC-6)
class BudgetIn(BaseModel):
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    category: str = Field(min_length=1, max_length=50)
    amount: float = Field(gt=0)


@router.post("/budgets")
def save_budget(b: BudgetIn, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    """Saving the same month and category again replaces the amount."""
    cat = b.category.strip().lower()
    item = db.query(Budget).filter_by(month=b.month, category=cat).first()
    if item:
        item.amount = b.amount
    else:
        item = Budget(month=b.month, category=cat, amount=b.amount)
        db.add(item)
    db.commit()
    audit.log(db, u.id, "save_budget", "budget", item.id, f"{b.month} {cat} {b.amount}")
    return {"id": item.id, "month": item.month, "category": item.category, "amount": item.amount}


class OpeningBalanceIn(BaseModel):
    section: str = Field(pattern="^(asset|liability)$")
    name: str = Field(min_length=1, max_length=50)
    amount: float = Field(ge=0)  # 0 removes the line from the balance sheet


@router.post("/opening-balances")
def save_opening_balance(b: OpeningBalanceIn, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    name = b.name.strip().lower().replace(" ", "_")
    item = db.query(OpeningBalance).filter_by(section=b.section, name=name).first()
    if item:
        item.amount = b.amount
    else:
        item = OpeningBalance(section=b.section, name=name, amount=b.amount)
        db.add(item)
    db.commit()
    audit.log(db, u.id, "save_opening_balance", "opening_balance", item.id, f"{b.section} {name} {b.amount}")
    return {"id": item.id, "section": item.section, "name": item.name, "amount": item.amount}


def balance_sheet(db: Session, entries: list, as_of: date) -> dict:
    """Position on the as_of date. Unreconciled vouchers are payables; other expenses are treated as paid."""
    upto = [e for e in entries if e.entry_date <= as_of]
    retained = sum(e.amount if e.entry_type == "revenue" else -e.amount for e in upto)
    booked = {e.source for e in upto}
    payable = sum(p.amount for p in db.query(Payment).filter_by(payment_status="issued").all()
                  if f"invoice:{p.invoice_id}" in booked)
    assets = {"cash": retained + payable}
    liabilities = {"accounts_payable": payable}
    opening_capital = 0
    for o in db.query(OpeningBalance).all():
        if not o.amount:
            continue
        side = assets if o.section == "asset" else liabilities
        side[o.name] = side.get(o.name, 0) + o.amount
        opening_capital += o.amount if o.section == "asset" else -o.amount
    total_assets, total_liabilities = sum(assets.values()), sum(liabilities.values())
    return {"assets": assets, "liabilities": liabilities,
            "total_assets": total_assets, "total_liabilities": total_liabilities,
            "equity": total_assets - total_liabilities,
            "equity_breakdown": {"opening_capital": opening_capital, "retained_earnings": retained},
            "note": "Based on opening balances and ledger entries. Depreciation and tax accounts are not included."}


class ReportIn(BaseModel):
    from_date: Optional[date] = None
    to_date: Optional[date] = None


@router.post("/reports/generate")
def gen_report(b: ReportIn, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN, AUDITOR))):
    q = db.query(LedgerEntry)
    all_entries = q.all()
    if not all_entries:
        raise HTTPException(404, "No ledger data yet")
    start, end = b.from_date or date.min, b.to_date or date.max
    ent = [e for e in all_entries if start <= e.entry_date <= end]
    if not ent:
        raise HTTPException(404, "No data for this period")
    rev = sum(e.amount for e in ent if e.entry_type == "revenue")
    exp = sum(e.amount for e in ent if e.entry_type == "expense")
    by_cat = {}
    for e in ent:
        if e.entry_type == "expense":
            by_cat[e.category] = by_cat.get(e.category, 0) + e.amount
    pnl = {"revenue": rev, "expenses": exp, "expenses_by_category": by_cat, "net_profit": rev - exp}
    bs = balance_sheet(db, all_entries, end)
    months = {}
    for e in all_entries:
        k = e.entry_date.strftime("%Y-%m")
        months[k] = months.get(k, 0) + (e.amount if e.entry_type == "revenue" else -e.amount)
    labels = sorted(months)
    fc = analytics.forecast([months[k] for k in labels], months=labels)
    variance = analytics.budget_variance(
        [(x.month, x.category, x.amount) for x in db.query(Budget).all()],
        [(e.entry_date.strftime("%Y-%m"), e.category, e.amount) for e in all_entries if e.entry_type == "expense"],
        start.strftime("%Y-%m") if b.from_date else "0000-00",
        end.strftime("%Y-%m") if b.to_date else "9999-99")
    content = {"budget_variance": variance, "pnl": pnl, "balance_sheet": bs, "forecast": fc, "summary": summary_text(pnl, fc),
               "kb_note": "Figures come from processed ledger entries."}
    period = f"{b.from_date or 'start'} to {b.to_date or 'today'}"
    rep = FinancialReport(report_type="full", period=period, content=json.dumps(content, default=str), generated_by=u.id)
    db.add(rep); db.commit()
    audit.log(db, u.id, "generate_report", "report", rep.id, period)
    return {"report_id": rep.id, "generated_at": rep.generated_at, "period": period, **content}


@router.get("/reports")
def list_reports(db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN, AUDITOR))):
    return [{"id": r.id, "period": r.period, "generated_at": r.generated_at,
             "content": json.loads(r.content)} for r in db.query(FinancialReport).order_by(FinancialReport.id.desc()).all()]
