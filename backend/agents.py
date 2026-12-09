"""All agent logic (simplified, rule-based). Agents are pure functions: no DB access,
so the Orchestrator can run them concurrently and safely."""
import io, os, re, csv, json, hashlib, urllib.request
from datetime import datetime
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar

from dotenv import load_dotenv
load_dotenv()

# ---------------------------------------------------------------- Local LLM (Ollama)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:1.5b")
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "30m")   # keeps the model in memory between invoices
# Set EXPLAIN_WITH_LLM=0 to write the tax / risk explanations from fixed templates (no model call, much faster).
EXPLAIN_WITH_LLM = os.getenv("EXPLAIN_WITH_LLM", "1") != "0"
os.environ.setdefault("OMP_THREAD_LIMIT", "1")   # one thread per tesseract run; the passes run side by side instead


def llm(prompt: str, as_json: bool = False, timeout: int = 90):
    """Call the local Ollama model. Returns None if Ollama is not reachable (caller falls back)."""
    body = {"model": OLLAMA_MODEL, "stream": False, "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": {"temperature": 0, "num_predict": 400 if as_json else 120},   # a field list / 2 sentences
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
    if not EXPLAIN_WITH_LLM:
        return fallback, "template"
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


def _tess(image, psm):
    import pytesseract
    try:
        return pytesseract.image_to_string(image, config=f"--psm {psm}")
    except Exception:
        return ""


def _merge_ocr(chunks):
    """Join OCR passes without repeated lines (first pass = primary text)."""
    seen, lines = set(), []
    for chunk in chunks:
        for line in chunk.splitlines():
            key = re.sub(r"[^a-z0-9]", "", line.lower())
            if not key or key in seen:                     # skip blank and repeated lines
                continue
            seen.add(key)
            lines.append(line.rstrip())
    return "\n".join(lines)


def _ocr_enough(text: str) -> bool:
    """True when the first OCR pass already gives every required field AND each one is found in the text.
    A utility bill keeps its dates in a header table that the extra passes recover, so it never stops early."""
    try:
        f = regex_fields(text)
        if f.get("category") == "utility" or any(f.get(k) is None for k in REQUIRED_KEYS):
            return False
        checks, _ = verify_fields(f, text)
        return all(checks.get(k) for k in REQUIRED_KEYS)
    except Exception:
        return False


def _ocr_image(img, single_pass=False):
    """OCR with a fast path. Pass 1 (whole page) runs alone; if it already yields every required field the
    other passes are skipped. Otherwise the 4 extra passes (header crop, footer crop, 2 layout modes) run
    side by side. Tesseract often loses a table in one mode and reads it fine in another."""
    import pytesseract
    from PIL import Image, ImageOps
    cmd = os.getenv("TESSERACT_CMD")
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd
    img = ImageOps.autocontrast(img.convert("L"))          # grayscale + contrast
    if img.width < 3000:                                   # upscale small screenshots
        s = 3000 / img.width
        img = img.resize((3000, int(img.height * s)), Image.LANCZOS)
    if single_pass:                                        # bank statements: keep row order and repeated rows
        return pytesseract.image_to_string(img, config="--psm 6")
    first = _tess(img, 6)
    if _ocr_enough(_merge_ocr([first])):
        return _merge_ocr([first])
    w, h = img.size
    top = img.crop((0, 0, w, int(h * 0.45)))               # header: date table
    bottom = img.crop((0, int(h * 0.55), w, h))            # footer: payment stub
    extra = [(top, 6), (bottom, 6), (img, 4), (img, 11)]
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as ex:
        chunks = list(ex.map(lambda a: _tess(*a), extra))   # tesseract is an external program: threads run in parallel
    return _merge_ocr([first] + chunks)

def read_text(filename: str, data: bytes, single_pass: bool = False, max_pages: int = 3):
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
            pages = [pdf[i].render(scale=2).to_pil() for i in range(min(len(pdf), max_pages))]
            with ThreadPoolExecutor(max_workers=min(3, len(pages) or 1)) as ex:
                parts = list(ex.map(lambda im: _ocr_image(im, single_pass), pages))
            return "\n".join(parts), True
        if name.endswith((".png", ".jpg", ".jpeg")):
            from PIL import Image
            return _ocr_image(Image.open(io.BytesIO(data)), single_pass), True
        if name.endswith(".eml"):
            return _read_eml(data, single_pass, max_pages)
        return data.decode("utf-8", errors="ignore"), False
    except Exception:
        return "", False  # unreadable -> goes to the manual entry queue


_EML_ATTACH_EXT = (".pdf", ".png", ".jpg", ".jpeg", ".txt")


def _read_eml(data: bytes, single_pass: bool = False, max_pages: int = 3):
    """Email: body text plus the text/OCR of PDF / image / txt attachments. Headers (From, Date) are left out
    on purpose, because 'From:' and 'Date:' lines would be mistaken for the vendor and the invoice date.
    A file whose whole content is base64 text is decoded first."""
    import base64
    from email import policy
    from email.parser import BytesParser

    stripped = b"".join(data.split())
    if stripped and re.fullmatch(rb"[A-Za-z0-9+/=]+", stripped) and len(stripped) % 4 == 0:
        try:                                               # whole file is base64
            data = base64.b64decode(stripped, validate=True)
        except Exception:
            pass

    msg = BytesParser(policy=policy.default).parsebytes(data)
    parts, ocr_used = [], False
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is not None:
        t = body.get_content()
        if body.get_content_type() == "text/html":
            t = re.sub(r"(?is)<(script|style).*?</\1>", " ", t)
            t = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", t)
            t = re.sub(r"<[^>]+>", " ", t)
        parts.append(t)
    for att in msg.iter_attachments():
        fn = (att.get_filename() or "").lower()
        if not fn.endswith(_EML_ATTACH_EXT):
            continue
        payload = att.get_payload(decode=True)
        if payload:
            t, o = read_text(fn, payload, single_pass, max_pages)
            parts.append(t)
            ocr_used = ocr_used or o
    text = "\n".join(p for p in parts if p and p.strip())
    return text or data.decode("utf-8", errors="ignore"), ocr_used


# ---------------------------------------------------------------- Dates
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y",
                "%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%d/%b/%Y", "%d-%b-%y",
                "%b %d, %Y", "%b %d %Y", "%B %d, %Y", "%B %d %Y",
                "%d/%m/%y", "%d-%m-%y", "%d %b %y", "%d %B %y", "%d/%b/%y")

_MDY_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%m-%d-%y") + DATE_FORMATS
_MDY = ContextVar("mdy", default=False)      # per request: does this document write 12/08/2026 as month first?
_NUMERIC_DATE = re.compile(r"(?<!\d)(\d{1,2})[/-](\d{1,2})[/-]\d{2,4}(?!\d)")


def _set_date_order(text: str):
    """Decide once per document whether numeric dates are day-first (Pakistan, default) or month-first (US).
    An unambiguous date such as 25/12/2026 or 12/25/2026 decides it; otherwise a '$' with no PKR/Rs means US."""
    pairs = [(int(a), int(b)) for a, b in _NUMERIC_DATE.findall(text)]
    if any(a > 12 for a, _ in pairs):
        mdy = False
    elif any(b > 12 for _, b in pairs):
        mdy = True
    else:
        mdy = "$" in text and not re.search(r"\bpkr\b|\brs\b", text, re.I)
    _MDY.set(mdy)


def parse_date(s):
    # Day-first is tried before month-first, unless _set_date_order found a US-style document.
    s = re.sub(r"(?<=[A-Za-z])\.", "", str(s))
    s = re.sub(r"\s+", " ", s).strip()

    # Handle compact OCR dates: 18APR17 -> 18 APR 17
    s = re.sub(
        r"^(\d{1,2})([A-Za-z]{3,})(\d{2,4})$",
        r"\1 \2 \3",
        s
    )

    for fmt in (_MDY_FORMATS if _MDY.get() else DATE_FORMATS):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass

    return None



_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DATE_PAT = (r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
            r"\d{1,2}[ \-/]?" + _MONTHS + r"[ \-/,]*\d{2,4}|" + _MONTHS + r"\.? \d{1,2},? \d{4})")

_MONTH_YEAR = re.compile(r"\b" + _MONTHS + r"[\s\-/]*\d{2,4}\b", re.I)
# "d.te" tolerates one wrong OCR character (DATE read as DOTE, DAIE ...)
_DATE_LABELS = [("connection", r"connection\s*d.te"), ("reading", r"reading\s*d.te"),
                ("issue", r"(?:issue|invoice|bill)\s*d.te|date\s*of\s*issue"),
                ("due", r"due\s*d.te|payment\s*due")]


def _header_table(text: str) -> dict:
    """Table layout: the labels are on one line and the values on the line below.
    Pairs them by order. Returns {} if the number of dates does not match the number of labels."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        found = sorted((m.start(), name) for name, pat in _DATE_LABELS
                       for m in [re.search(pat, line, re.I)] if m)
        if len(found) < 2:
            continue
        for nxt in lines[i + 1:i + 3]:
            dates = re.findall(DATE_PAT, nxt, re.I)
            if len(dates) == len(found):
                out = {name: parse_date(d) for (_, name), d in zip(found, dates)}
                m = _MONTH_YEAR.search(re.sub(DATE_PAT, " ", nxt, flags=re.I))
                out["month"] = m.group(0) if m else None
                return out
    return {}


def _repair_year(d, ref):
    """OCR reads a '1' in the year as '4' (2017 -> 2047). If d is exactly 30 years after ref
    in the same month, return d with ref's year, else d unchanged."""
    if d > ref and d.month == ref.month and d.year - ref.year == 30:
        try:
            return d.replace(year=ref.year)
        except ValueError:                             # 29 Feb
            return d
    return d


def _date_row(text: str) -> dict:
    """Recover utility bill dates when OCR loses their labels."""

    for line in text.splitlines():
        matches = re.findall(DATE_PAT, line, re.I)

        if len(matches) not in (3, 4):
            continue

        dates = [parse_date(d) for d in matches]

        if any(d is None for d in dates):
            continue

        names = ["connection", "reading", "issue", "due"][-len(dates):]
        out = dict(zip(names, dates))

        out["issue"] = _repair_year(out["issue"], out["due"])
        if out["issue"] <= out["due"]:
            return out

    return {}


_STUB = re.compile(r"(" + _MONTHS + r"[ \-]\d{2})\s*[-–—]\s*\d{2} \d{5} \S{5,9}[^\n]*?[-–—]\s*"
                   r"(\d{1,2} [A-Za-z]{3,9} \d{2,4})[ \t]*$", re.M | re.I)


def _stub(text: str) -> dict:
    """Payment stub line: 'Apr 17 - 03 12212 1416306 - CR 000000297 - 18 APR 17' (month, ref, amount, due date)."""
    m = _STUB.search(text)
    return {"month": m.group(1), "due": parse_date(m.group(2))} if m else {}


_NOT_ISSUE_LINE = re.compile(r"connect|reading|due|payable|after|within|expir|valid", re.I)


def _guess_date(text: str, exclude=()):
    """Unlabelled fallback: first date on a line that is not about connection/reading/due/payment."""
    for line in text.splitlines():
        if _NOT_ISSUE_LINE.search(line):
            continue
        for d in re.findall(DATE_PAT, line, re.I):
            p = parse_date(d)
            if p and p not in exclude:
                return p
    return None


# ---------------------------------------------------------------- Numbers
def _num(s):
    """Handles 1,234.56 / 1.234,56 / 1 095,24 / Rs. 4,500."""
    s = str(s)
    m = re.search(r"-?\d[\d\s.,]*", s)      # number starts at the first digit
    if not m:
        return None
    s = re.sub(r"\s", "", m.group(0)).rstrip(".,")   # drop inner spaces and trailing . ,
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
# If any of these is missing after regex/template, the local LLM is asked.
REQUIRED_KEYS = ["invoice_number", "vendor_name", "invoice_date", "total_amount"]
# due_date and po_number are optional: many invoices carry no PO (the PO is its own record now), so a missing
# one must not lower the score. po_number is still READ, because the three-way match uses it to find the PO.
_CONF_KEYS = [k for k in FIELD_KEYS if k not in ("due_date", "po_number")]


def _confidence(f: dict) -> float:
    """Share of the APPLICABLE fields that were found. A utility bill has no purchase order and
    carries several taxes that are not read, so those two are not counted as missing."""
    keys = [k for k in _CONF_KEYS if not (f.get("category") == "utility" and k == "tax_amount")]
    return round(sum(1 for k in keys if f.get(k) is not None) / len(keys), 2)

# An amount: grouped thousands (space , .) with optional 1-2 digit decimals, or a plain number.
AMT = r"(\d{1,3}(?:[ \u00a0,.]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"

_TOTAL_LABEL = re.compile(
    r"(?<!sub)(?<!sub )(?:grand\s*total|total(?:\s*(?:amount|due|payable|bill|invoice))?|amount\s*(?:due|payable)|"
    r"net\s*(?:payable|amount)|payable\s*within\s*(?:the\s*)?due\s*date|balance\s*due|bill\s*amount|current\s*bill|payable)",
    re.I)
_NOT_TOTAL_LINE = re.compile(r"total\s*(?:sales\s*)?(?:tax|vat|gst)|units|kwh|qty|quantity|arrear|after\s*due|usage|\bdays\b", re.I)
_STRONG_TOTAL = re.compile(r"amount\s*(?:due|payable)|total\s*(?:amount\s*)?(?:due|payable)|grand\s*total|"
                           r"balance\s*due|net\s*payable|payable\s*within", re.I)


def _total_row(text: str):
    """Amounts on the last 'total / amount payable' line (not Subtotal, taxes, units or the late-payment amount).
    A summary row such as 'Total $ 995,67 $ 99,57 $ 1 095,24' gives [net, tax, gross]."""
    strong, weak = [], []              # "amount due" style lines win over a plain "Total ..." line
    for line in text.splitlines():
        m = _TOTAL_LABEL.search(line)
        if not m or _NOT_TOTAL_LINE.search(line):
            continue
        got = [n for n in (_num(a) for a in re.findall(AMT, line[m.end():])) if n is not None]
        if got:
            if _STRONG_TOTAL.search(line):
                strong = got
            else:
                weak = got
    return strong or weak


_AMT_ANY = re.compile(r"\d{1,3}(?:[ ,.]\d{3})+(?:[.,]\d{1,2})?(?!\d)|\d+(?:[.,]\d{1,2})?(?!\d)")


def _find_triple(text: str):
    """Returns (net, tax, gross) where net + tax == gross and gross is the largest such total."""
    nums = sorted({n for n in (_num(x) for x in _AMT_ANY.findall(text)) if n and n > 0})
    best = None
    for g in reversed(nums):                       # start from the biggest total
        for t in nums:
            if t >= g:
                break
            n = round(g - t, 2)
            if n > t and n in nums:                # net is bigger than tax
                best = (n, t, g)
                break
        if best:
            break
    return best


# ---------------------------------------------------------------- Field extraction (regex)
INV_NO_LABELS = [
    r"(?:invoice|bill|receipt|challan|voucher|statement)\s*(?:no\.?|number|num\.?|id|#)",
    r"(?:reference|ref\.?)\s*(?:no\.?|number|num\.?|id|#)",
    r"(?:consumer|customer|account|subscriber)\s*(?:no\.?|number|num\.?|id|#)",
]
ID_VALUE = r"(\d+(?: \d+){0,3}(?: ?[A-Za-z])?(?![A-Za-z0-9\-/])|(?=[A-Za-z0-9\-/]*\d)[A-Za-z0-9][A-Za-z0-9\-/]*)"

_ACCOUNT_LINE = re.compile(r"^\s*(\d{4,6}-\d{4,6})\s*$", re.M)   # e.g. 67890-12345 alone on a line
_REF14 = re.compile(r"(?<!\d)(\d{2} \d{5} \d{7}(?: ?[A-Za-z])?)(?![A-Za-z0-9\-/])")


def _inv_number(text: str, utility: bool = False):
    """Invoice/bill number first, then reference number, then consumer/account number.
    For utility bills the reference number comes first ("Bill No" there is only a print-batch number)."""
    labels = INV_NO_LABELS
    if utility:
        m = _REF14.search(text)                        # full reference, e.g. 03 12212 1416306 R
        if m:
            return m.group(1).strip()
        labels = [INV_NO_LABELS[1], INV_NO_LABELS[2], INV_NO_LABELS[0]]
    for lab in labels:
        m = re.findall(lab + r"\s*[:\-.]?\s*" + ID_VALUE, text, re.I)
        if m:
            return m[-1].strip()
    if utility:                                        # OCR often separates the value from its label
        m = _ACCOUNT_LINE.search(text)
        return m.group(1) if m else None
    return None


NUM_SEP = " / "   # joins a reference number and the billing month: "14 12345 1234567 U / OCT-26"
_BILL_MONTH = re.compile(
    r"bill(?:ing)?\s*month\s*[:\-]?\s*(" + _MONTHS + r"[\s\-/,]*\d{2,4}|\d{1,2}[/\-]\d{2,4})", re.I)


def _add_bill_month(f: dict, text: str) -> dict:
    """A utility bill repeats the same reference number every month. Adding the billing month
    makes each bill's number unique (and the duplicate check meaningful)."""
    num = f.get("invoice_number")
    if f.get("category") != "utility" or not num or NUM_SEP in num:
        return f
    m = _BILL_MONTH.search(text)
    month = m.group(1) if m else (_header_table(text).get("month") or _stub(text).get("month"))
    if month:
        f["invoice_number"] = num + NUM_SEP + re.sub(r"\s+", " ", month.strip())
    return f


def _token_found(token: str, text: str) -> bool:
    """True if the token appears in the text as a whole token (spaces may differ, e.g. after OCR)."""
    pat = r"\s+".join(re.escape(p) for p in str(token).split())
    return bool(re.search(r"(?<![A-Za-z0-9\-/])" + pat + r"(?![A-Za-z0-9\-/])", text, re.I))


def _clean_vendor(v):
    if not v:
        return v
    v = re.sub(r"^[^A-Za-z]+", "", str(v))              # drop leading junk like '4.) _'
    v = re.split(r"[^A-Za-z0-9 &.,()'\-/]", v, maxsplit=1)[0]
    words = v.split()
    while words and (len(re.sub(r"\W", "", words[-1])) <= 1 or re.fullmatch(r"\d{1,2}", words[-1])):
        words.pop()
    return " ".join(words).strip(" .,-") or None


_UTIL_NAME = re.compile(
    r"(?<![A-Za-z])([A-Za-z]+(?: [A-Za-z]+){0,3} (?:ELECTRIC|ELECTRICITY|POWER|GAS|WATER|TELECOM)"
    r"(?: [A-Za-z]+){0,2} (?:COMPANY|LIMITED|LTD|CORPORATION|AUTHORITY))")

def _utility_vendor(text: str):
    m = _UTIL_NAME.search(text)
    return m.group(1) if m else None


_COMPANY_HINT = re.compile(
    r"\b(ltd|limited|pvt|private|llc|inc|corp|corporation|company|co|traders|enterprises|industries|"
    r"stores?|mart|suppliers?|supplies|supply|solutions|services|associates|electric(?:ity)?|power|gas|water|"
    r"telecom|bank|international)\b", re.I)
_NOT_A_NAME = re.compile(
    r"^(tax\s*)?(invoice|bill|receipt|statement|original|duplicate|copy|page|customer|consumer)\b|^\W*$|"
    r"billing|account|amount|reading|summary", re.I)


def _header_vendor(text: str):
    """No 'Vendor:' label: take the first company-looking line at the top of the document."""
    lines = [re.sub(r"^[^A-Za-z0-9]+", "", l.strip(" \t|*#-_=")) for l in text.splitlines() if l.strip()]
    for l in lines[:8]:
        if (3 <= len(l) <= 80 and not _NOT_A_NAME.search(l) and not _DATE_ANY.search(l)
                and _COMPANY_HINT.search(l)
                and not re.search(r"\d{4,}", l) and not re.search(r":\s*\S", l)):
            return l
    return None


_UTILITY = re.compile(
    r"\b(?:lesco|fesco|iesco|mepco|gepco|pesco|hesco|sepco|qesco|tesco|k-?electric|wapda|ssgc|sngpl|ptcl|"
    r"nayatel|stormfiber|wasa)\b|"
    r"units\s*consumed|(?:consumer|meter)\s*(?:no|number|id)\b|\bkwh\b|\bccf\b|"
    r"(?:electricity|gas|water|internet|telephone|phone|utility)\s*bill|"
    r"electric(?:ity)?\s*(?:power\s*company|consumer\s*bill)|"
    r"(?:electric|power)\s*(?:supply|distribution)\s*company|sui\s*(?:northern|southern)", re.I)


def _category(text: str):
    """utility (electricity, gas, water, phone, internet), services, or goods."""
    if _UTILITY.search(text):
        return "utility"
    return "services" if re.search(r"service", text, re.I) else "goods"


# An amount followed by CR ("297 CR", OCR "297¢R") or a stub written "CR 000000297" = credit balance.
_CREDIT = re.compile(r"\d[\d,.]*\s*[C¢]\s*R\b|(?<![A-Za-z])CR\s+0{3,}\d+", re.I)


def _is_credit(text: str) -> bool:
    return bool(_CREDIT.search(text))


def _apply_credit(f: dict, text: str) -> dict:
    """Credit bill: nothing is payable. Record total 0 (never the credit figure as a payable total)."""
    if f.get("category") == "utility" and _is_credit(text):
        f["total_amount"] = 0.0
        f["tax_amount"] = None
    return f


def regex_fields(text: str) -> dict:
    """Fast deterministic pass (used first, like a template)."""
    _set_date_order(text)
    def find(pattern, flags=re.I):
        m = re.findall(pattern, text, flags)
        return m[-1].strip() if m else None

    cat = _category(text)
    row = _total_row(text)
    total = row[-1] if row else None
    tax = _num(find(r"\b(?:sales\s*tax|vat|gst|pra|tax)(?:\s*\(?\d+(?:\.\d+)?%\)?)?\s*[:\-]?\s*(?:\$|pkr|rs\.?)?\s*" + AMT) or "")
    if tax is None and len(row) == 3 and abs(row[0] + row[1] - row[2]) <= 1:
        tax = row[1]                                   # summary row: net, tax, gross
    tri = None if cat == "utility" else _find_triple(text)   # a utility bill's parts (electric + gas) are not net + tax
    # net + tax = gross is trusted only when it agrees with the total line (avoids chance matches on busy bills)
    if tri and (total is None or abs(total - tri[0]) < 0.01 or abs(total - tri[2]) < 0.01):
        total, tax = tri[2], tri[1]

    due = parse_date(find(r"\b(?:due\s*date|payment\s*due|payable\s*by|pay\s*by|last\s*date(?:\s*of\s*payment)?|due\s*on)"
                          r"\s*[:\-]?\s*" + DATE_PAT) or "")
    inv_date = parse_date(find(r"(?<!due )\b(?:invoice\s*date|bill(?:ing)?\s*date|issue\s*date|date\s*of\s*issue|"
                               r"issued(?:\s*on)?|dated?)\s*[:\-]?\s*" + DATE_PAT) or "")
    tbl = _header_table(text) or (_date_row(text) if cat == "utility" else {})                         # labels on one line, values on the line below
    stub = _stub(text)                                 # payment stub at the bottom
    inv_date = tbl.get("issue") or inv_date
    due = tbl.get("due") or due or stub.get("due")
    if inv_date is None and cat != "utility":          # never guess an issue date on a utility bill
        inv_date = _guess_date(text, exclude={due})

    vendor = (_clean_vendor(find(r"(?:(?:vendor|supplier|seller|issued\s*by|sold\s*by|bill(?:ed)?\s*from|biller|payee|"
                             r"merchant|from)\s*[:\-]|company\s*name\s*[:\-]|company\s*:)\s*([^\n]+)"))
          or _clean_vendor(_header_vendor(text))
          or _clean_vendor(_utility_vendor(text)))

    f = {
        "invoice_number": _inv_number(text, cat == "utility"),
        "vendor_name": vendor,
        "invoice_date": inv_date,
        "due_date": due,
        "total_amount": total,
        "tax_amount": tax,
        "po_number": find(r"(?:\bPO|Purchase Order)\s*(?:No\.?|Number|#)?\s*[:\-]\s*([A-Za-z0-9][A-Za-z0-9\-/]*)", 0),
    }
    f["category"] = cat
    f = _add_bill_month(f, text)

    # "PO-9003": the label regex can swallow the dash and keep only "9003". Restore the full token.
    po = f.get("po_number")
    if po:
        m = re.search(r"\b(PO[-/]" + re.escape(str(po)) + r")\b", text, re.I)
        if m:
            f["po_number"] = m.group(1)
    else:                                              # no label at all, but a PO-xxxx token exists
        m = re.search(r"\b(PO[-/]\d[A-Za-z0-9\-/]*)", text, re.I)
        if m:
            f["po_number"] = m.group(1)

    f = _sane(f, text)
    return _apply_credit(f, text)                      # after _sane, which would blank a 0 total


def _sane(f: dict, text: str = "") -> dict:
    """Stop a wrong extraction from being treated as 'complete'."""
    t, tax = f.get("total_amount"), f.get("tax_amount")
    if t is not None and t <= 0:
        f["total_amount"] = t = None
    if tax is not None and (tax < 0 or (t and tax >= t)):
        f["tax_amount"] = None
    if f.get("invoice_date") and f.get("due_date") and f["due_date"] < f["invoice_date"]:
        f["due_date"] = None
    # If total + tax equals some number in the text, that number is the real total (net was taken as total)
    t, tax = f.get("total_amount"), f.get("tax_amount")
    if t and tax and text:
        nums = {round(n, 2) for n in (_num(x) for x in re.findall(r"\d[\d\s.,]*\d", text)) if n}
        if round(t + tax, 2) in nums:
            f["total_amount"] = round(t + tax, 2)
    return f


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


FEWSHOT = """Extract the fields of an invoice, bill or receipt. Reply ONLY with JSON using keys: vendor_name, \
invoice_number (the invoice, bill or reference number), invoice_date (YYYY-MM-DD), due_date (YYYY-MM-DD), \
total_amount (the amount to pay, as a number), tax_amount (number), po_number. Copy names and identifiers \
exactly as written, including prefixes such as PO- or INV-. Use null if a field is not present. \
Never copy values from the examples.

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

Example 4
TEXT:
Lahore Electric Supply Company (LESCO)
Reference No: 14 12345 1234567 U
Billing Month: OCT-26
Issue Date: 03-11-2026
Due Date: 13-11-2026
Units Consumed: 412
GST: 1,850.00
Payable within due date: 14,250
Payable after due date: 14,950
JSON:
{"vendor_name": "Lahore Electric Supply Company (LESCO)", "invoice_number": "14 12345 1234567 U", \
"invoice_date": "2026-11-03", "due_date": "2026-11-13", "total_amount": 14250, "tax_amount": 1850, \
"po_number": null}

Now the real document.
TEXT:
"""

_DATE_ANY = re.compile(DATE_PAT, re.I)


def verify_fields(f: dict, text: str):
    """Check that each extracted value really appears in the document text.
    Returns (checks, warnings). checks: {field: True/False}, only for fields that have a value."""
    _set_date_order(text)
    amounts = {round(n, 2) for n in (_num(x) for x in _AMT_ANY.findall(text)) if n}
    dates = {parse_date(d) for d in _DATE_ANY.findall(text)} - {None}
    credit = _category(text) == "utility" and _is_credit(text)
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
        if v:                                          # "ref / OCT-26": every part must be on the document
            checks[k] = all(_token_found(p, text) for p in str(v).split(NUM_SEP))
    for k in ("total_amount", "tax_amount"):
        v = f.get(k)
        if v is not None and not credit:               # a credit bill's total is 0 by rule, not read from text
            checks[k] = round(float(v), 2) in amounts
    for k in ("invoice_date", "due_date"):
        v = f.get(k)
        if v:
            checks[k] = v in dates or any(_repair_year(d, v) == v for d in dates)
            if checks[k] and v not in dates:
                warnings.append(f"{k} '{v}' was corrected for a misread year in the scan: please confirm it.")

    for k, ok in checks.items():
        if not ok:
            warnings.append(f"{k} '{f.get(k)}' was not found in the document exactly as extracted.")

    if credit:
        warnings.append("This bill shows a credit balance (amount followed by CR): nothing is payable. "
                        "Total is recorded as 0.")

    t, x = f.get("total_amount"), f.get("tax_amount")
    if t and x is not None and t > x:
        if round(t - x, 2) not in amounts:
            warnings.append("Net amount (total minus tax) is not shown on the document: "
                            "total or tax may be wrong.")
        rate = x / (t - x) * 100
        if rate > 30:
            warnings.append(f"Tax is {rate:.0f}% of the net amount, which is unusually high.")
    return checks, warnings


def _merge_ai(f: dict, ai: dict, text: str, credit: bool):
    """Fill EMPTY fields from the model's answer. A value is kept only if it really appears in the OCR text."""
    empty = (None, "", "null")
    amounts = {round(n, 2) for n in (_num(x) for x in _AMT_ANY.findall(text)) if n}
    text_dates = {parse_date(d) for d in re.findall(DATE_PAT, text, re.I)} - {None}
    for k in ("vendor_name", "invoice_number", "po_number"):
        if f.get(k) is None and ai.get(k) not in empty:
            v = str(ai[k]).strip()
            if _token_found(v, text):
                f[k] = v
    for k in ("total_amount", "tax_amount"):
        if credit or f.get(k) is not None or ai.get(k) in empty:
            continue
        v = _num(ai[k])
        if v is not None and round(v, 2) in amounts:
            f[k] = v
    for k in ("invoice_date", "due_date"):
        if f.get(k) is None and ai.get(k) not in empty:
            d = parse_date(ai[k])
            if d is None or d not in text_dates:
                continue                               # a date the model made up is dropped
            if k == "invoice_date" and d == f.get("due_date"):
                continue                               # the model returned the due date as issue date
            f[k] = d
    return f


def extract_fields(text: str, templates=None):
    """Template first (known repeat vendors), then regex, then the local LLM ONLY if a required
    field is still missing. Returns (fields, confidence, llm_used, method)."""
    f = regex_fields(text)
    if not text.strip():
        return f, 0.0, False, "none"

    tf = template_fields(text, templates)
    method = "regex"
    if len(tf) > 1:                                # vendor name alone is not a real template hit
        f.update(tf)                               # template values win over regex
        f = _sane(f, text)
        method = "template"

    llm_used = False
    if any(f.get(k) is None for k in REQUIRED_KEYS):
        ai = llm(FEWSHOT + text[:4000] + "\nJSON:", as_json=True)
        if isinstance(ai, dict):
            f = _merge_ai(f, ai, text, f.get("category") == "utility" and _is_credit(text))
            f["vendor_name"] = _clean_vendor(f.get("vendor_name"))
            f = _sane(f, text)
            f = _add_bill_month(f, text)
            llm_used, method = True, method + "+llm"

    f = _apply_credit(f, text)                     # _sane blanks a 0 total, so restore it
    return f, _confidence(f), llm_used, method


def three_way_match(inv: dict, po: dict | None, grn: dict | None, tol: float = 1.0) -> dict:
    """Deterministic Invoice vs PO vs GRN match (compares inclusive totals)."""
    if inv.get("category") == "utility":
        return {"status": "not_required", "discrepancy": 0.0, "po_id": None, "grn_id": None,
                "details": "Utility bills do not have a purchase order, so no three-way match is needed."}
    if not po:
        if not inv.get("po_number"):                   # the invoice itself carries no PO number
            limit = inv.get("po_required_above")
            if limit is not None and inv["total_amount"] <= limit:
                return {"status": "not_required", "discrepancy": 0.0, "po_id": None, "grn_id": None,
                        "details": f"No PO number on the invoice. A PO is only required above PKR {limit:,.0f}."}
            return {"status": "missing_po", "discrepancy": 0.0, "po_id": None, "grn_id": None,
                    "details": "No PO number on the invoice, and a purchase order is required for this amount."}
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


# Column names banks use, lower-cased. A statement may have one signed Amount column or Debit + Credit columns.
_COLS = {
    "date": ("date", "transaction date", "txn date", "trans date", "value date", "posting date"),
    "description": ("description", "narration", "details", "particulars", "remarks", "transaction details"),
    "amount": ("amount",),
    "debit": ("debit", "debit amount", "withdrawal", "withdrawals", "dr"),
    "credit": ("credit", "credit amount", "deposit", "deposits", "cr"),
    "reference": ("reference", "reference no", "reference number", "ref", "ref no", "ref no.",
                  "cheque no", "chq no", "transaction id"),
}


def _signed_num(s):
    """Number with its sign: -450.00, (450.00) and '450.00 DR' are money out; '450.00 CR' is money in."""
    s = str(s).strip()
    n = _num(s)
    if n is None:
        return None
    if s.startswith("(") or re.search(r"\bDR\b", s, re.I):
        return -abs(n)
    return abs(n) if re.search(r"\bCR\b", s, re.I) else n


def _statement_row(rec: dict):
    """One table record (CSV / Excel) -> {date, description, amount, reference}, or None if it has no amount."""
    def pick(key):
        return next((rec[n] for n in _COLS[key] if rec.get(n)), "")
    amt = _signed_num(pick("amount"))
    if amt is None:                                     # separate Debit / Credit columns
        dr, cr = _num(pick("debit")), _num(pick("credit"))
        if dr is None and cr is None:
            return None
        amt = abs(cr or 0.0) - abs(dr or 0.0)
    return {"date": parse_date(pick("date")), "description": pick("description"),
            "amount": amt, "reference": pick("reference")}


def _xlsx_records(data: bytes):
    from openpyxl import load_workbook
    rows = list(load_workbook(io.BytesIO(data), read_only=True, data_only=True).active.iter_rows(values_only=True))
    cell = lambda c: "" if c is None else (c.isoformat()[:10] if hasattr(c, "isoformat") else str(c).strip())
    for i, r in enumerate(rows[:15]):                   # the header row may be below a bank logo / title
        heads = [cell(c).lower() for c in r]
        if any(h in _COLS["date"] for h in heads) and any(
                h in _COLS["amount"] + _COLS["debit"] + _COLS["credit"] for h in heads):
            return [dict(zip(heads, (cell(c) for c in row))) for row in rows[i + 1:]]
    return []


_STMT_AMT = re.compile(r"(?<![\d.,])\(?-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}\)?(?:\s?(?:CR|DR)\b)?(?![\d]|\.\d)", re.I)
_BALANCE_LINE = re.compile(r"opening|closing|brought forward|carried forward|b/f|c/f|balance", re.I)
_MONEY_IN = re.compile(r"\b(?:credit|cr|deposit|received|refund|salary|transfer from)\b", re.I)
_MONEY_OUT = re.compile(r"\b(?:debit|dr|withdraw\w*|paid|payment|purchase|transfer to|chq|cheque|atm|fee|charges)\b", re.I)


def _text_statement_rows(text: str):
    """Rows from PDF / scan text: a line with a date and amounts with two decimals is a transaction.
    Sign comes from: -, (), CR/DR; else the running balance (it went down = money out); else the words.
    Returns (rows, number_of_rows_whose_sign_was_guessed)."""
    rows, prev_bal, guessed = [], None, 0
    for line in (l.strip() for l in text.splitlines()):
        if not line:
            continue
        dm = re.search(DATE_PAT, line, re.I)
        d = parse_date(dm.group(0)) if dm else None
        amts = list(_STMT_AMT.finditer(line)) if d else []
        if not d:                                       # description that wrapped onto the next line
            if rows and not _STMT_AMT.search(line):
                rows[-1]["description"] = (rows[-1]["description"] + " " + line).strip()
            continue
        if not amts:
            continue
        desc = line[:dm.start()] + " " + line[dm.end():]
        for m in reversed(amts):
            desc = desc.replace(m.group(0), " ", 1)
        desc = re.sub(r"\s+", " ", desc).strip(" |-")
        vals = [(_signed_num(m.group(0)), m.group(0)) for m in amts]
        if _BALANCE_LINE.search(desc):                  # opening / closing balance row, not a transaction
            if re.search(r"opening|brought forward|b/f", desc, re.I):
                prev_bal = abs(vals[-1][0])
            continue
        balance = None
        if len(vals) >= 2:                              # last number is the running balance
            balance = vals[-1][0]
            vals = vals[:-1]
        n, raw = next(((n, r) for n, r in vals if n), vals[0])
        sign = (-1 if n < 0 else 1) if re.search(r"^\(|^-|\b(?:CR|DR)\b", raw.strip(), re.I) else None
        if sign is None and balance is not None and prev_bal is not None:
            if abs(prev_bal - abs(n) - balance) <= 0.01:
                sign = -1
            elif abs(prev_bal + abs(n) - balance) <= 0.01:
                sign = 1
        if sign is None:
            sign = 1 if _MONEY_IN.search(desc) else -1 if _MONEY_OUT.search(desc) else None
        if sign is None:
            sign, guessed = 1, guessed + 1              # unknown: treat as money IN, which is never matched to a voucher
        if balance is not None:
            prev_bal = balance
        rows.append({"date": d, "description": desc, "amount": sign * abs(n), "reference": ""})
    return rows, guessed


def parse_statement(ext: str, data: bytes):
    """Bank statement in CSV, Excel (.xlsx), text PDF, scanned PDF or image (.png / .jpg).
    CSV / Excel columns: date, description, amount (or debit + credit), reference.
    Amount keeps its sign: negative = money out, positive = money in. Returns (rows, notes)."""
    ext, notes = ext.lower(), []
    try:
        if ext in (".csv", ".xlsx"):
            if ext == ".csv":
                text = data.decode("utf-8-sig", errors="ignore")
                _set_date_order(text)
                recs = [{(k or "").strip().lower(): (v.strip() if isinstance(v, str) else "") for k, v in r.items()}
                        for r in csv.DictReader(io.StringIO(text))]
            else:
                recs = _xlsx_records(data)
            return [r for r in map(_statement_row, recs) if r], notes
        text, ocr = read_text("statement" + ext, data, single_pass=True, max_pages=10)
        _set_date_order(text)
        rows, guessed = _text_statement_rows(text)
        if rows:
            notes.append(("Read from a scan with OCR" if ocr else "Read from a PDF") +
                         ": please check the rows below against the statement.")
        if guessed:
            notes.append(f"{guessed} row(s) had no clear debit/credit sign and were treated as money IN.")
        return rows, notes
    except ImportError:
        return [], ["Excel files need the openpyxl package: pip install openpyxl"]
    except Exception as e:
        return [], [f"Could not read this file: {e}"]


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
    return {"subject": subject, "body": body, "to": to, "mailto": mailto if len(mailto) < 1800 else None,
        "copy_to_clipboard": len(mailto) >= 1800}


# ---------------------------------------------------------------- Compliance & Tax (simplified)
KB_VERSION = "kb-v1-demo"
# DEMO knowledge base: verify these rates/clauses against current FBR / PRA notifications.
KB = {
    "goods": {"clause_id": "STA-1990-s3(1)", "rate": 18.0},
    "services": {"clause_id": "PRA-2012-s3", "rate": 16.0},
}


def tax_check(inv: dict) -> dict:
    if inv.get("category") == "utility":
        return {"status": "uncertain", "confidence": 0.4, "clause_id": None, "rate": None,
                "explanation": "Utility bills carry several taxes and surcharges and no verified rule is stored "
                               "for them, so please check the tax manually.",
                "explained_by": "template"}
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
    if match["status"] not in ("matched", "not_required"):
        return "R4a_match_discrepancy", "human_review", match["details"]
    if amount > approval_limit:
        return "R4b_high_value_gate", "human_review", f"Amount {amount:,.0f} exceeds approval limit {approval_limit:,.0f}."
    return "R5_auto_approve", "approved", "Tax valid, risk low, three-way match OK."