"""Measure how well the Transaction agent extracts invoice fields, against labelled data.

Mode A - folder of invoice images + one JSON per image (Kaggle dataset 1.1). Images are run through the real
OCR step (agents.read_text), then the real extractor:
  python eval/eval_extraction.py --folder data/invoices --limit 100
Mode B - a JSONL file with {"text": "...", "truth": {...}} per line (use for Hugging Face dataset 1.2 text):
  python eval/eval_extraction.py --jsonl data/receipts.jsonl
Add --llm to also use Ollama (slower; the regex-only score is the baseline).

Ground-truth key names differ between datasets, so ALIASES below maps them. Open one JSON file from your download,
and if a key isn't listed, add it to ALIASES.
"""
import argparse, glob, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agents  # noqa: E402

ALIASES = {
    "invoice_number": ["invoice_number", "invoice_no", "invoice_id", "invoice no", "number"],
    "vendor_name": ["vendor_name", "seller", "seller_name", "vendor", "supplier", "store", "from"],
    "invoice_date": ["invoice_date", "date", "issue_date"],
    "total_amount": ["total_amount", "total", "grand_total", "amount_due"],
    "tax_amount": ["tax_amount", "tax", "sales_tax", "vat"],
}
FIELDS = list(ALIASES)


def pick(d, names):
    """Find the first alias present, searching nested dicts too."""
    low = {k.lower(): v for k, v in d.items() if not isinstance(v, (dict, list))} if isinstance(d, dict) else {}
    for n in names:
        if n.lower() in low and low[n.lower()] not in (None, ""):
            return low[n.lower()]
    for v in (d.values() if isinstance(d, dict) else []):
        if isinstance(v, dict):
            r = pick(v, names)
            if r is not None: return r
    return None


def norm(field, v):
    if v is None: return None
    if field in ("total_amount", "tax_amount"):
        n = agents._num(str(v));  return None if n is None else round(float(n), 2)
    if field == "invoice_date":
        d = v if hasattr(v, "isoformat") else agents.parse_date(str(v));  return d.isoformat() if d else None
    return re.sub(r"[^a-z0-9]", "", str(v).lower())


def match(field, pred, truth):
    p, t = norm(field, pred), norm(field, truth)
    if t is None: return None                      # no label for this field: skip
    if p is None: return False
    if field in ("total_amount", "tax_amount"): return abs(p - t) <= 0.01
    if field == "vendor_name": return p == t or p in t or t in p
    return p == t


def samples(a):
    if a.jsonl:
        for line in open(a.jsonl):
            r = json.loads(line); yield r["text"], r["truth"]
    else:
        for jpath in sorted(glob.glob(os.path.join(a.folder, "*.json")))[: a.limit]:
            img = next((jpath[:-5] + e for e in (".jpg", ".jpeg", ".png") if os.path.exists(jpath[:-5] + e)), None)
            if not img: continue
            truth = json.load(open(jpath))
            yield agents.read_text(os.path.basename(img), open(img, "rb").read()), truth


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder"); ap.add_argument("--jsonl"); ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--llm", action="store_true")
    a = ap.parse_args()
    if not (a.folder or a.jsonl): ap.error("give --folder or --jsonl")
    hits = {f: [0, 0] for f in FIELDS}; full = n = 0
    for text, truth in samples(a):
        pred = agents.extract_fields(text)[0] if a.llm else agents.regex_fields(text)[0]
        ok_all = True
        for f in FIELDS:
            r = match(f, pred.get(f), pick(truth, ALIASES[f]))
            if r is None: continue
            hits[f][1] += 1; hits[f][0] += bool(r); ok_all &= bool(r)
        full += ok_all; n += 1
    print(f"{n} documents ({'regex + Ollama' if a.llm else 'regex only'})")
    for f, (h, t) in hits.items():
        print(f"  {f:15s} {h:4d}/{t:<4d} {100*h/t if t else 0:5.1f}%")
    print(f"  all fields correct: {full}/{n} = {100*full/n if n else 0:.1f}%")
