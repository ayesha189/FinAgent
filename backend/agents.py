"""All agent logic (simplified, rule-based). Agents are pure functions: no DB access,
so the Orchestrator can run them concurrently and safely."""
import io, os, re, csv, json, hashlib, urllib.request
from datetime import datetime, date
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
load_dotenv()

# ---------------------------------------------------------------- Local LLM (Ollama)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:1.5b")


def llm(prompt: str, as_json: bool = False, timeout: int = 90):
    """Call the local Ollama model. Returns None if Ollama is not reachable (caller falls back)."""
    body = {"model": OLLAMA_MODEL, "stream": False, "options": {"temperature": 0},
            "messages": [{"role": "user", "content": prompt}]}
    if as_json:
        body["format"] = "json"
    try:
        req = urllib.request.Request(OLLAMA_URL + "/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = json.loads(r.read())["message"]["content"].strip()
        return json.loads(text) if as_json else text
    except Exception:
        return None


def explain(facts: str, fallback: str):
    """LLM only EXPLAINS a decision that rules already made. Returns (text, who_wrote_it)."""
    t = llm("You are a finance assistant. Write exactly 1 or 2 short sentences for a finance "
            "officer, using ONLY the facts below. Do not add general advice, do not invent "
            "facts or numbers, and do not say 'potential' or 'could'.\n\nFACTS:\n" + facts,
            timeout=60)
    return (t, "ollama") if t else (fallback, "template")


def ollama_status():
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=3) as r:
            names = [m["name"] for m in json.loads(r.read()).get("models", [])]
        return {"running": True, "model": OLLAMA_MODEL,
                "model_available": any(n == OLLAMA_MODEL or n.startswith(OLLAMA_MODEL) for n in names),
                "installed_models": names}
    except Exception:
        return {"running": False, "model": OLLAMA_MODEL, "model_available": False, "installed_models": []}


# ---------------------------------------------------------------- Transaction Processing
OCR_MIN_CHARS = 30   # a PDF with less text than this is treated as a scan


def _ocr_image(img):
    import pytesseract
    cmd = os.getenv("TESSERACT_CMD")
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd
    return pytesseract.image_to_string(img)


def read_text(filename: str, data: bytes):
    """Step 1 of two-step reading. Returns (text, ocr_used)."""
    name = filename.lower()
    try:
        if name.endswith(".pdf"):
            from pypdf import PdfReader
            txt = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
            if len(txt.strip()) >= OCR_MIN_CHARS:
                return txt, False                      # real text layer, no OCR needed
            import pypdfium2 as pdfium                 # scanned PDF: render pages, then OCR
            pdf = pdfium.PdfDocument(data)
            parts = [_ocr_image(pdf[i].render(scale=2).to_pil()) for i in range(min(len(pdf), 3))]
            return "\n".join(parts), True
        if name.endswith((".png", ".jpg", ".jpeg")):
            from PIL import Image
            return _ocr_image(Image.open(io.BytesIO(data))), True
        return data.decode("utf-8", errors="ignore"), False
    except Exception:
        return "", False  # unreadable -> goes to the manual entry queue


def parse_date(s):
    # day-first is tried before month-first, so 03/04/2017 is read as 3 April.
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(s).strip(), fmt).date()
        except ValueError:
            pass
    return None

def _num(s):
    """Handles 1,234.56 / 1.234,56 / 1 095,24 / Rs. 4,500."""
    s = str(s)
    m = re.search(r"-?\d[\d\s.,]*", s)      # pehle digit se number shuru
    if not m:
        return None
    s = re.sub(r"\s", "", m.group(0)).rstrip(".,")   # andar ke spaces, aakhri . , hata do
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = head.replace(",", "") + "." + tail if len(tail) <= 2 else s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None
FIELD_KEYS = ["invoice_number", "vendor_name", "invoice_date", "due_date",
              "total_amount", "tax_amount", "po_number"]
# If any of these is missing after regex, the local LLM is asked. due_date and po_number are optional.
MUST_HAVE = ["invoice_number", "vendor_name", "invoice_date", "total_amount", "tax_amount"]

# An amount: grouped thousands (space , .) with optional 1-2 digit decimals, or a plain number.
AMT = r"(\d{1,3}(?:[ \u00a0,.]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"


def _total_row(text: str):
    """Amounts on the last 'Total' line (not Subtotal / Total tax). A summary row such as
    'Total $ 995,67 $ 99,57 $ 1 095,24' gives [net, tax, gross]."""
    nums = []
    for line in text.splitlines():
        m = re.search(r"(?<!sub)(?<!sub )total", line, re.I)
        if not m or re.search(r"total\s*(?:sales\s*)?(?:tax|vat|gst)", line, re.I):
            continue
        got = [n for n in (_num(a) for a in re.findall(AMT, line[m.end():])) if n is not None]
        if got:
            nums = got
    return nums

_AMT_ANY = re.compile(r"\d{1,3}(?:[ ,.]\d{3})+(?:[.,]\d{1,2})?(?!\d)|\d+(?:[.,]\d{1,2})?(?!\d)")


def _find_triple(text: str):
    """Returns (net, tax, gross) where net + tax == gross and gross is the largest such total."""
    nums = sorted({n for n in (_num(x) for x in _AMT_ANY.findall(text)) if n and n > 0})
    best = None
    for g in reversed(nums):                       # bade total se shuru
        for t in nums:
            if t >= g:
                break
            n = round(g - t, 2)
            if n > t and n in nums:                # net tax se bada hota hai
                best = (n, t, g)
                break
        if best:
            break
    return best

def regex_fields(text: str):
    """Fast deterministic pass (used first, like a template)."""
    def find(pattern, flags=re.I):
        m = re.findall(pattern, text, flags)
        return m[-1].strip() if m else None

    date_pat = r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4})"
    row = _total_row(text)
    total = row[-1] if row else None
    tax = _num(find(r"\b(?:sales\s*tax|vat|gst|pra|tax)(?:\s*\(?\d+%\)?)?\s*[:\-]?\s*(?:\$|pkr|rs\.?)?\s*" + AMT) or "")
    if tax is None and len(row) == 3 and abs(row[0] + row[1] - row[2]) <= 1:
        tax = row[1]                                   # summary row: net, tax, gross
    tri = _find_triple(text)
    if tri:                                            # net + tax = gross mil gaya: sab se bharosemand
        total, tax = tri[2], tri[1]
    due = parse_date(find(r"due\s*date\s*[:\-]\s*" + date_pat) or "")
    inv_date = parse_date(find(r"(?<!due )date(?:\s*of\s*issue)?\s*[:\-]\s*" + date_pat) or "")
    if inv_date is None:                               # label nahi hai: pehli date jo due date na ho
        for d in re.findall(date_pat, text):
            p = parse_date(d)
            if p and p != due:
                inv_date = p
                break

    f = {
        "invoice_number": find(r"invoice\s*(?:no\.?|number|#)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-/]*)"),
        "vendor_name": find(r"(?:vendor|supplier|seller|from)\s*[:\-]\s*([^\n]+)"),
        "invoice_date": inv_date,
        "due_date": due,
        "total_amount": total,
        "tax_amount": tax,
        "po_number": find(r"(?:\bPO|Purchase Order)\s*(?:No\.?|Number|#)?\s*[:\-]\s*([A-Za-z0-9][A-Za-z0-9\-/]*)", 0),
    }
    f["category"] = "services" if re.search(r"service", text, re.I) else "goods" # rule-based class
        # "PO-9003": the label regex can swallow the dash and keep only "9003". Restore the full token.
    po = f.get("po_number")
    if po:
        m = re.search(r"\b(PO[-/]" + re.escape(str(po)) + r")\b", text, re.I)
        if m:
            f["po_number"] = m.group(1)
    else:                                          # no label at all, but a PO-xxxx token exists
        m = re.search(r"\b(PO[-/]\d[A-Za-z0-9\-/]*)", text, re.I)
        if m:
            f["po_number"] = m.group(1)
    f = _sane(f, text)                                 # galat match ko yahin pakdo
    keys = [k for k in FIELD_KEYS if k != "due_date"]  # due_date optional hai
    confidence = round(sum(1 for k in keys if f[k] is not None) / len(keys), 2)
    return f, confidence


def _sane(f: dict, text: str = "") -> dict:
    """Galat extraction ko 'complete' maan lene se bachao."""
    t, tax = f.get("total_amount"), f.get("tax_amount")
    if t is not None and t <= 0:
        f["total_amount"] = t = None
    if tax is not None and (tax < 0 or (t and tax >= t)):
        f["tax_amount"] = None
    if f.get("invoice_date") and f.get("due_date") and f["due_date"] < f["invoice_date"]:
        f["due_date"] = None
    # Agar total + tax text mein kisi number ke barabar hai, to asal total wohi hai (net ko total samajh liya gaya tha)
    t, tax = f.get("total_amount"), f.get("tax_amount")
    if t and tax and text:
        nums = {round(n, 2) for n in (_num(x) for x in re.findall(r"\d[\d\s.,]*\d", text)) if n}
        if round(t + tax, 2) in nums:
            f["total_amount"] = round(t + tax, 2)
    return f

REQUIRED_KEYS = ["invoice_number", "vendor_name", "invoice_date", "total_amount"]
_CONF_KEYS = [k for k in FIELD_KEYS if k != "due_date"]   # due_date optional hai


def template_fields(text: str, templates):
    """templates: list of {"vendor_name", "patterns": {field: regex with ONE capture group}}.
    The first template whose vendor name appears in the text is applied.
    Returns {} if no template matches, else a dict of fields (always includes vendor_name)."""
    low = text.lower()
    for t in sorted(templates or [], key=lambda t: -len(t["vendor_name"])):   # longest name first
        if t["vendor_name"].lower() not in low:
            continue
        out = {"vendor_name": t["vendor_name"]}
        for k, pat in (t.get("patterns") or {}).items():
            if k not in FIELD_KEYS:
                continue
            try:
                m = re.search(pat, text, re.I)
            except re.error:
                continue
            if not m:
                continue
            raw = m.group(1).strip()
            if k in ("total_amount", "tax_amount"):
                v = _num(raw)
            elif k in ("invoice_date", "due_date"):
                v = parse_date(raw)
            else:
                v = raw
            if v not in (None, ""):
                out[k] = v
        return out
    return {}
FEWSHOT = """Extract invoice fields. Reply ONLY with JSON using keys: vendor_name, invoice_number, \
invoice_date (YYYY-MM-DD), due_date (YYYY-MM-DD), total_amount (number), tax_amount (number), \
po_number. Copy identifiers exactly as written, including prefixes such as PO- or INV-. \
Use null if a field is not present. Never copy values from the examples.

Example 1
TEXT:
ALPHA TRADERS
Invoice No: AT-1042
Date: 15/03/2026
Due Date: 14/04/2026
PO No: PO-7788
Subtotal: 20,000.00
Sales Tax 18%: 3,600.00
Total: 23,600.00
JSON:
{"vendor_name": "Alpha Traders", "invoice_number": "AT-1042", "invoice_date": "2026-03-15", \
"due_date": "2026-04-14", "total_amount": 23600, "tax_amount": 3600, "po_number": "PO-7788"}

Example 2
TEXT:
Bill from: Karachi Stationers
Bill #: KS/26/311
Issued: 2026-02-02
Order ref: PO-1203
Amount payable: Rs. 5,310
of which GST: Rs. 810
JSON:
{"vendor_name": "Karachi Stationers", "invoice_number": "KS/26/311", "invoice_date": "2026-02-02", \
"due_date": null, "total_amount": 5310, "tax_amount": 810, "po_number": "PO-1203"}

Example 3
TEXT:
Invoice no: 55120934
Date of issue: 11/30/2025
Seller:
Nord Handel GmbH
Total $ 800,00 $ 80,00 $ 880,00
JSON:
{"vendor_name": "Nord Handel GmbH", "invoice_number": "55120934", "invoice_date": "2025-11-30", \
"due_date": null, "total_amount": 880, "tax_amount": 80, "po_number": null}

Now the real invoice.
TEXT:
"""

_DATE_ANY = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}")


def verify_fields(f: dict, text: str):
    """Check that each extracted value really appears in the document text.
    Returns (checks, warnings). checks: {field: True/False}, only for fields that have a value."""
    ntext = re.sub(r"[^a-z0-9]", "", text.lower())
    amounts = {round(n, 2) for n in (_num(x) for x in _AMT_ANY.findall(text)) if n}
    dates = {parse_date(d) for d in _DATE_ANY.findall(text)} - {None}
    checks, warnings = {}, []
    v = f.get("vendor_name")
    if v:
        words = re.findall(r"[A-Za-z0-9]+", str(v))
        # whole name, not a piece of a longer token such as "TEST" inside "TEST-604"
        pat = (r"(?<![A-Za-z0-9])(?<![A-Za-z0-9][\-/])"
               + r"[\s\-.,&]*".join(re.escape(w) for w in words)
               + r"(?![A-Za-z0-9])(?![\-/][A-Za-z0-9])")
        checks["vendor_name"] = bool(words) and bool(re.search(pat, text, re.I))
    for k in ("invoice_number", "po_number"):          # whole token: "9003" must not be part of "PO-9003"
        v = f.get(k)
        if v:
            checks[k] = bool(re.search(r"(?<![A-Za-z0-9\-/])" + re.escape(str(v)) + r"(?![A-Za-z0-9\-/])",
                                       text, re.I))
    for k in ("total_amount", "tax_amount"):
        v = f.get(k)
        if v is not None:
            checks[k] = round(float(v), 2) in amounts
    for k in ("invoice_date", "due_date"):
        v = f.get(k)
        if v:
            checks[k] = v in dates

    for k, ok in checks.items():
        if not ok:
            warnings.append(f"{k} '{f.get(k)}' was not found in the document exactly as extracted.")

    t, x = f.get("total_amount"), f.get("tax_amount")
    if t and x is not None and t > x:
        if round(t - x, 2) not in amounts:
            warnings.append("Net amount (total minus tax) is not shown on the document: "
                            "total or tax may be wrong.")
        rate = x / (t - x) * 100
        if rate > 30:
            warnings.append(f"Tax is {rate:.0f}% of the net amount, which is unusually high.")
    return checks, warnings

def extract_fields(text: str, templates=None):
    """Template first (known repeat vendors), then regex, then the local LLM ONLY if a required
    field is still missing. Returns (fields, confidence, llm_used, method)."""
    f, conf = regex_fields(text)
    if not text.strip():
        return f, 0.0, False, "none"

    tf = template_fields(text, templates)
    used_template = len(tf) > 1                    # vendor name alone is not a real template hit
    if used_template:
        f.update(tf)                               # template values win over regex
        f = _sane(f, text)
        conf = round(sum(1 for k in _CONF_KEYS if f.get(k) is not None) / len(_CONF_KEYS), 2)

    missing = [k for k in REQUIRED_KEYS if f.get(k) is None]
    if not missing:
        return f, conf, False, ("template" if used_template else "regex")   # Ollama skip

    ai = llm(FEWSHOT + text[:4000] + "\nJSON:", as_json=True)
    if not isinstance(ai, dict):
        return f, conf, False, ("template" if used_template else "regex")   # Ollama band

    for k in ("vendor_name", "invoice_number", "po_number"):
        if f.get(k) is None and ai.get(k) not in (None, "", "null"):
            f[k] = str(ai[k]).strip()
    for k in ("total_amount", "tax_amount"):
        if f.get(k) is None and ai.get(k) not in (None, "", "null"):
            f[k] = _num(ai[k])
    for k in ("invoice_date", "due_date"):
        if f.get(k) is None and ai.get(k) not in (None, "", "null"):
            f[k] = parse_date(ai[k])
    f = _sane(f, text)
    conf = round(sum(1 for k in _CONF_KEYS if f.get(k) is not None) / len(_CONF_KEYS), 2)
    return f, conf, True, ("template+llm" if used_template else "regex+llm")

def three_way_match(inv: dict, po: dict | None, grn: dict | None, tol: float = 1.0) -> dict:
    """Deterministic Invoice vs PO vs GRN match (compares inclusive totals)."""
    if not po:
        return {"status": "missing_po", "discrepancy": 0.0, "po_id": None, "grn_id": None,
                "details": "No purchase order found for this invoice's PO number."}
    if not grn:
        return {"status": "missing_grn", "discrepancy": 0.0, "po_id": po["id"], "grn_id": None,
                "details": "No goods-received note found for this purchase order."}
    d_po = abs(inv["total_amount"] - po["total_amount"])
    d_grn = abs(inv["total_amount"] - grn["received_amount"])
    diff = max(d_po, d_grn)
    if diff <= tol:
        return {"status": "matched", "discrepancy": 0.0, "po_id": po["id"], "grn_id": grn["id"],
                "details": "Invoice, PO and GRN amounts agree."}
    return {"status": "mismatch", "discrepancy": round(diff, 2), "po_id": po["id"], "grn_id": grn["id"],
            "details": f"Invoice {inv['total_amount']} vs PO {po['total_amount']} vs GRN {grn['received_amount']}."}


def make_payment_file(voucher_no, vendor, invoice_no, amount, folder="batches"):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{voucher_no}.csv")
    content = f"voucher,vendor,invoice,amount\n{voucher_no},{vendor},{invoice_no},{amount}\n".encode()
    with open(path, "wb") as fh:
        fh.write(content)
    return path, hashlib.sha256(content).hexdigest()


def file_hash(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def parse_statement(data: bytes):
    """Bank statement CSV with columns: date, description, amount, reference.
    Amount keeps its sign: negative = money out, positive = money in."""
    rows = []
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="ignore")))
    for r in reader:
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        amt = _num(r.get("amount", ""))
        if amt is None:
            continue
        rows.append({"date": parse_date(r.get("date", "")), "description": r.get("description", ""),
                     "amount": amt, "reference": r.get("reference", "")})
    return rows


def reconcile(bank_rows, ledger_rows):
    """ledger_rows: dicts with id, voucher_number, invoice_number, amount, date.
    Only money-out (negative) bank rows are matched to vouchers. Money-in rows are credit_entry."""
    used, out = set(), []
    for i, b in enumerate(bank_rows):
        if b["amount"] >= 0:
            out.append({"bank_index": i, "payment_id": None, "status": "credit_entry", "discrepancy": 0.0})
            continue
        paid = -b["amount"]
        text = (b["reference"] + " " + b["description"]).lower()
        hit = next((l for l in ledger_rows if l["id"] not in used and (
            l["voucher_number"].lower() in text or
            (l["invoice_number"] and l["invoice_number"].lower() in text))), None)
        if not hit:
            hit = next((l for l in ledger_rows if l["id"] not in used
                        and abs(l["amount"] - paid) < 0.01
                        and (not b["date"] or abs((b["date"] - l["date"]).days) <= 5)), None)
        if hit:
            used.add(hit["id"])
            diff = round(paid - hit["amount"], 2)
            out.append({"bank_index": i, "payment_id": hit["id"],
                        "status": "matched" if abs(diff) < 0.01 else "amount_mismatch", "discrepancy": diff})
        else:
            out.append({"bank_index": i, "payment_id": None, "status": "unmatched_bank", "discrepancy": paid})
    for l in ledger_rows:
        if l["id"] not in used:
            out.append({"bank_index": None, "payment_id": l["id"], "status": "unmatched_ledger",
                        "discrepancy": -l["amount"]})
    return out


def draft_dispute(vendor, invoice_no, ledger_amount, bank_amount, to="", max_len=700):
    diff = round(bank_amount - ledger_amount, 2)
    body = (f"Dear {vendor},\n\nDuring reconciliation we found a difference on invoice {invoice_no}. "
            f"Our records show PKR {ledger_amount:,.2f}, the bank shows PKR {bank_amount:,.2f} "
            f"(difference PKR {diff:,.2f}). Please review and confirm the correct amount.\n\nRegards,\nFinance Team")[:max_len]
    subject = f"Payment discrepancy - invoice {invoice_no}"
    mailto = f"mailto:{to}?subject={quote(subject)}&body={quote(body)}"
    return {"subject": subject, "body": body, "mailto": mailto if len(mailto) < 1800 else None,
            "copy_to_clipboard": len(mailto) >= 1800}


# ---------------------------------------------------------------- Compliance & Tax (simplified)
KB_VERSION = "kb-v1-demo"
# DEMO knowledge base: verify these rates/clauses against current FBR / PRA notifications.
KB = {
    "goods": {"clause_id": "STA-1990-s3(1)", "rate": 18.0},
    "services": {"clause_id": "PRA-2012-s3", "rate": 16.0},
}


def tax_check(inv: dict) -> dict:
    kb = KB.get(inv["category"])
    total, tax = inv["total_amount"], inv["tax_amount"]
    base = (total - tax) if (total is not None and tax is not None) else None
    if not kb or base is None or base <= 0 or tax == 0:
        return {"status": "uncertain", "confidence": 0.4, "clause_id": None, "rate": None,
                "explanation": "Tax data missing or unclear: uncertain, needs manual review."}
    rate = round(tax / base * 100, 2)
    ok = abs(rate - kb["rate"]) <= 0.5
    fallback = (f"Tax charged at {rate}% matches the required {kb['rate']}% ({kb['clause_id']})." if ok else
                f"Tax charged at {rate}% but {kb['rate']}% is required ({kb['clause_id']}).")
    text, who = explain(f"Invoice category: {inv['category']}. Tax charged: {rate}%. Required rate: {kb['rate']}% "
                        f"under clause {kb['clause_id']}. Verdict: {'compliant' if ok else 'non-compliant'}. "
                        f"Mention the clause number.", fallback)
    if kb["clause_id"] not in text:  # a clause number is mandatory
        text = f"{text} (Clause {kb['clause_id']})"
    return {"status": "compliant" if ok else "non_compliant", "confidence": 0.95 if ok else 0.9,
            "clause_id": kb["clause_id"], "rate": rate, "explanation": text, "explained_by": who}


# ---------------------------------------------------------------- Risk & Anomaly (rule-based)
def risk_check(inv: dict, ctx: dict) -> dict:
    amount, score, why = inv["total_amount"], 0, []
    hard = False
    if ctx["duplicate"]:
        hard, score = True, score + 100
        why.append("Duplicate invoice: same vendor and invoice number already exists.")
    if ctx["blacklisted"]:
        hard, score = True, score + 100
        why.append("Vendor is blacklisted.")
    if ctx["vendor_avg"] and amount > 3 * ctx["vendor_avg"]:
        score += 50
        why.append(f"Amount is more than 3x this vendor's average ({ctx['vendor_avg']:.0f}).")
    if ctx["vendor_count"] == 0 and amount >= ctx["high_amount"]:
        score += 40
        why.append("High amount from a first-time vendor.")
    if inv["invoice_date"] and inv["invoice_date"].weekday() >= 5:
        score += 15
        why.append("Invoice dated on a weekend.")
    if amount >= 10000 and amount % 1000 == 0:
        score += 10
        why.append("Round-number amount.")
    flag = "hard" if hard else ("soft" if score >= ctx["risk_limit"] else "none")
    base = " ".join(why) or "No risk signals found."
    who = "template"
    if why:
        facts = (f"Risk score: {score} (limit {ctx['risk_limit']}). Result: {flag}. "
                 f"Invoice amount: {amount:.0f}. Rules that fired: " + base)
        base, who = explain(facts, base)
    return {"score": score, "flag": flag, "method": "rule_based", "explanation": base, "explained_by": who}


# ---------------------------------------------------------------- Orchestrator
def run_agents(inv, po, grn, risk_ctx, timeout=180):
    """Run the three agents concurrently; an agent that fails/times out is reported as stuck.
    The executor is NOT used as a context manager: that would wait for slow threads
    to finish and make the timeout useless."""
    results, stuck = {}, []
    ex = ThreadPoolExecutor(max_workers=3)
    futs = {"match": ex.submit(three_way_match, inv, po, grn),
            "tax": ex.submit(tax_check, inv),
            "risk": ex.submit(risk_check, inv, risk_ctx)}
    for name, fut in futs.items():
        try:
            results[name] = fut.result(timeout=timeout)
        except Exception:
            stuck.append(name)
    ex.shutdown(wait=False, cancel_futures=True)
    return results, stuck


def arbitrate(res, stuck, amount, approval_limit):
    """Fixed priority table from SRS Table 8. R4a/R4b are the extra safety gates."""
    if stuck:
        return "R6_timeout", "stuck", f"Agent(s) did not respond: {', '.join(stuck)}."
    risk, tax, match = res["risk"], res["tax"], res["match"]
    if risk["flag"] == "hard":
        return "R1_hard_flag", "human_review", risk["explanation"]
    if tax["status"] == "non_compliant" and tax["confidence"] >= 0.8:
        return "R2_non_compliant", "blocked", tax["explanation"]
    if risk["flag"] == "soft":
        return "R3_soft_flag", "human_review", risk["explanation"]
    if tax["status"] != "compliant" or tax["confidence"] < 0.8:
        return "R4_tax_uncertain", "human_review", tax["explanation"]
    if match["status"] != "matched":
        return "R4a_match_discrepancy", "human_review", match["details"]
    if amount > approval_limit:
        return "R4b_high_value_gate", "human_review", f"Amount {amount:,.0f} exceeds approval limit {approval_limit:,.0f}."
    return "R5_auto_approve", "approved", "Tax valid, risk low, three-way match OK."


# ---------------------------------------------------------------- Analytics & Reporting
def forecast(monthly_net: list, horizon: int = 3) -> dict:
    n = len(monthly_net)
    if n == 0:
        return {"method": "none", "note": "No history yet.", "values": []}
    if n < 6:
        avg = sum(monthly_net[-3:]) / len(monthly_net[-3:])
        return {"method": "moving_average", "note": "Less than 6 months of history: simple trend used.",
                "values": [round(avg, 2)] * horizon}
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(monthly_net) / n
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, monthly_net)) / sum((x - mx) ** 2 for x in xs)
    icpt = my - slope * mx
    if n >= 24:  # two full years: add a month-of-year seasonal adjustment on top of the trend
        resid = [y - (icpt + slope * x) for x, y in zip(xs, monthly_net)]
        season = [sum(resid[m::12]) / len(resid[m::12]) for m in range(12)]
        return {"method": "seasonal_trend", "note": "24+ months of history: linear trend plus yearly seasonality.",
                "values": [round(icpt + slope * (n + i) + season[(n + i) % 12], 2) for i in range(horizon)]}
    return {"method": "linear_trend", "note": "6+ months of history: linear trend used.",
            "values": [round(icpt + slope * (n + i), 2) for i in range(horizon)]}


def summary_text(pnl: dict, fc: dict) -> str:
    verdict = "profit" if pnl["net_profit"] >= 0 else "loss"
    txt = (f"For this period revenue was PKR {pnl['revenue']:,.0f} and expenses were PKR "
           f"{pnl['expenses']:,.0f}, giving a net {verdict} of PKR {abs(pnl['net_profit']):,.0f}.")
    if fc["values"]:
        txt += (f" Forecast ({fc['method']}) for the next month: PKR {fc['values'][0]:,.0f} net cash flow."
                f" {fc['note']}")
    text, _ = explain("Write a short management summary of these figures: " + txt, txt)
    return text