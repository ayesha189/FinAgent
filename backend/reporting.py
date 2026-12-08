"""Reporting: P&L, balance sheet and report endpoints."""
import json
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

import analytics
import audit
from agents import explain
from database import get_db
from models import User, LedgerEntry, Payment, FinancialReport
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
    # simplified balance sheet: cash = revenue - paid expenses; payables = issued-but-unreconciled vouchers
    paid = sum(p.amount for p in db.query(Payment).filter_by(payment_status="reconciled").all())
    payable = sum(p.amount for p in db.query(Payment).filter_by(payment_status="issued").all())
    cash = rev - paid
    bs = {"assets": {"cash": cash}, "liabilities": {"accounts_payable": payable},
          "equity": cash - payable, "note": "Simplified balance sheet"}
    months = {}
    for e in all_entries:
        k = e.entry_date.strftime("%Y-%m")
        months[k] = months.get(k, 0) + (e.amount if e.entry_type == "revenue" else -e.amount)
    series = [months[k] for k in sorted(months)]
    fc = analytics.forecast(series)
    content = {"pnl": pnl, "balance_sheet": bs, "forecast": fc, "summary": summary_text(pnl, fc),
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
