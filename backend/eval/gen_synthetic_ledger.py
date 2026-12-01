"""Generate a synthetic monthly ledger (trend + seasonality + noise) for the Analytics & Reporting agent.

  python eval/gen_synthetic_ledger.py --months 36 --csv data/ledger.csv          # CSV only
  python eval/gen_synthetic_ledger.py --months 36 --load-db                      # also insert into the app DB

Run from the backend/ folder. Seeded, so the numbers are reproducible for your report.
"""
import argparse, csv, os, random, sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REV_CATS = {"sales": 0.8, "services": 0.2}
EXP_CATS = {"inventory": 0.35, "salaries": 0.30, "rent": 0.10, "utilities": 0.07, "marketing": 0.08, "tax": 0.10}


def month_start(i, start=(2023, 1)):
    y, m = start[0] + (start[1] - 1 + i) // 12, (start[1] - 1 + i) % 12 + 1
    return date(y, m, 1)


def generate(months=36, seed=42, base_rev=4_000_000, growth=0.012, margin=0.18):
    rnd = random.Random(seed)
    rows = []
    for i in range(months):
        d0 = month_start(i)
        season = 1 + 0.18 * __import__("math").sin(2 * 3.14159 * (d0.month - 3) / 12)  # peak mid-year
        rev_total = base_rev * (1 + growth) ** i * season * rnd.uniform(0.94, 1.06)
        exp_total = rev_total * (1 - margin) * rnd.uniform(0.95, 1.05)
        for cats, total, kind in ((REV_CATS, rev_total, "revenue"), (EXP_CATS, exp_total, "expense")):
            for cat, share in cats.items():
                for _ in range(rnd.randint(2, 4)):  # a few entries per category per month
                    amt = total * share / 3 * rnd.uniform(0.7, 1.3)
                    rows.append({"entry_date": date(d0.year, d0.month, rnd.randint(1, 28)).isoformat(),
                                 "entry_type": kind, "category": cat, "amount": round(amt, 2),
                                 "source": "synthetic"})
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=36)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--csv", default="data/ledger.csv")
    ap.add_argument("--load-db", action="store_true", help="insert into the app database (adds rows; run once)")
    a = ap.parse_args()
    rows = generate(a.months, a.seed)
    os.makedirs(os.path.dirname(a.csv) or ".", exist_ok=True)
    with open(a.csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
    print(f"wrote {len(rows)} rows to {a.csv}")
    if a.load_db:
        from database import SessionLocal, Base, engine
        from models import LedgerEntry
        Base.metadata.create_all(engine)
        with SessionLocal() as db:
            if db.query(LedgerEntry).filter_by(source="synthetic").count():
                sys.exit("synthetic rows already in the DB - not adding again")
            db.add_all(LedgerEntry(entry_date=date.fromisoformat(r["entry_date"]), entry_type=r["entry_type"],
                                   category=r["category"], amount=r["amount"], source="synthetic") for r in rows)
            db.commit()
        print("loaded into the database")
