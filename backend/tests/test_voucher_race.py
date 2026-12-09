"""Run from backend/ folder:  python tests/test_voucher_race.py
Makes N test invoices, issues vouchers for all of them AT THE SAME TIME,
then checks for duplicate voucher numbers. Cleans up after itself."""
import sys, os, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import date
from database import SessionLocal
from models import Invoice, Payment, PaymentBatch, LedgerEntry
from main import issue_voucher

N = 10

# 1. Test invoices banao
db = SessionLocal()
ids = []
for i in range(N):
    inv = Invoice(vendor_name="Race Test Vendor", invoice_number=f"RACE-TEST-{i}",
                  invoice_date=date.today(), total_amount=1000 + i, tax_amount=0,
                  category="goods", processing_status="approved")
    db.add(inv)
    db.flush()
    ids.append(inv.id)
db.commit()
db.close()

# 2. Sab threads ek saath start hon
barrier = threading.Barrier(N)
vouchers, errors = [], []

def worker(inv_id):
    s = SessionLocal()
    try:
        inv = s.get(Invoice, inv_id)
        barrier.wait()                       # sab yahan ruk kar ek saath chalein
        vouchers.append(issue_voucher(s, inv, None)["voucher_number"])
    except Exception as e:
        errors.append(repr(e))
    finally:
        s.close()

threads = [threading.Thread(target=worker, args=(i,)) for i in ids]
for t in threads: t.start()
for t in threads: t.join()

# 3. Result
dups = sorted({v for v in vouchers if vouchers.count(v) > 1})
print(f"Vouchers issued : {len(vouchers)} / {N}")
print(f"Errors          : {errors or 'none'}")
print(f"Duplicates      : {dups or 'none'}")
print("RESULT:", "PASS" if not dups and not errors and len(vouchers) == N else "FAIL")

# 4. Cleanup (test data hata do)
db = SessionLocal()
pays = db.query(Payment).filter(Payment.invoice_id.in_(ids)).all()
batch_ids = {p.batch_id for p in pays}
for p in pays: db.delete(p)
db.flush()
for b in db.query(PaymentBatch).filter(PaymentBatch.id.in_(batch_ids)).all(): db.delete(b)
for iid in ids:
    for le in db.query(LedgerEntry).filter(LedgerEntry.source == f"invoice:{iid}").all(): db.delete(le)
    db.query(Invoice).filter(Invoice.id == iid).delete()
db.commit()
db.close()
print("Test data cleaned up.")