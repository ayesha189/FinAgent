# po_grn_extract.py: read purchase orders and goods-received notes from uploaded documents.
#
# Same idea as the invoice reader: label-based regex first, then the local model ONLY for fields that
# are still empty, and a model value is kept only if it really appears in the document text.
# Nothing here writes to the database. The officer checks the result and saves it on the screen.
import io, re, zipfile
from collections import Counter
import xml.etree.ElementTree as ET

import agents

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

KINDS = {
    "po":  ("vendor_name", "po_number", "po_date", "total_amount"),
    "grn": ("po_number", "grn_number", "received_date", "received_amount"),
}


# ------------------------------------------------------------------ Word (.docx), standard library only
def read_docx(data: bytes) -> str:
    """Text of a .docx: paragraphs, and table rows with cells joined by ' | ' (so 'PO No | PO-100' works)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read("word/document.xml"))

    def para(p):
        return "".join(t.text or "" for t in p.iter(_W + "t")).strip()

    lines = []
    body = root.find(_W + "body")
    for el in (body if body is not None else []):
        if el.tag == _W + "p":
            if t := para(el):
                lines.append(t)
        elif el.tag == _W + "tbl":
            for tr in el.iter(_W + "tr"):
                cells = [" ".join(filter(None, (para(p) for p in tc.iter(_W + "p"))))
                         for tc in tr.findall(_W + "tc")]
                if any(cells):
                    lines.append(" | ".join(cells))
    return "\n".join(lines)


def read_document(filename: str, data: bytes):
    """Returns (text, ocr_used). Word is read here; PDF, images, e-mail and text go through agents.read_text."""
    if filename.lower().endswith(".docx"):
        try:
            return read_docx(data), False
        except Exception:
            return "", False
    return agents.read_text(filename, data)


# ------------------------------------------------------------------ field finders
# The gap between a label and its value. A hyphen counts only when spaced ("PO - 300"), so that the
# "-" in "PO-300" stays part of the number instead of being swallowed as a separator.
_SEP = r"[\s:#.|]*(?:-\s+)?[\s:#.|]*"
_ID = r"([A-Za-z0-9][A-Za-z0-9\-/]*)"        # a document number such as PO-300 or GRN/2026/014
_AMT = r"(?:rs\.?|pkr|₨)?\s*(\d[\d\s,.]*)"


def _all_ids(pattern: str, text: str) -> list:
    """Every match whose captured number contains a digit (so 'PO Number' is never read as the number)."""
    out = []
    for m in re.finditer(pattern, text, re.I):
        v = m.group(1).strip("-/")
        if re.search(r"\d", v) and len(v) >= 2:
            out.append(v)
    return out


# A scan is OCR'd in several passes, so one field is often read more than once and some reads are noisy
# ("PO-903" / "P0903"). The value read most often wins; on a tie the earliest wins.
def _vote(values: list):
    if not values:
        return None
    c = Counter(values)
    best = max(c.values())
    return next(v for v in values if c[v] == best)


def _vote_id(cands: list):
    if not cands:
        return None
    groups: dict = {}
    for v in cands:          # O and 0 are treated as the same character, and separators are ignored, when grouping
        groups.setdefault(re.sub(r"[^A-Z0-9]", "", v.upper()).replace("O", "0"), []).append(v)
    best = max(groups.values(), key=len)
    # inside the winning group prefer the read that kept its hyphen (OCR drops hyphens, it never invents them),
    # then the one whose prefix is made of letters rather than digit look-alikes
    return max(best, key=lambda v: (("-" in v or "/" in v), len(re.match(r"[A-Za-z]*", v).group(0))))


def _find_po_number(text: str, own_label: bool):
    cands = _all_ids(r"\b(?:purchase\s*order|p\.?\s?o\.?)\s*(?:no\.?|number|num|ref\w*|#)?" + _SEP + _ID, text)
    cands += _all_ids(r"\b(P\.?O\.?[-/]\d[A-Za-z0-9\-/]*)", text)           # a bare "PO-300" with no label
    return _vote_id(cands)


def _find_grn_number(text: str):
    cands = _all_ids(r"\b(?:grn|g\.?r\.?n\.?|goods?\s*(?:received|receipt)\s*note)\s*(?:no\.?|number|num|#)?"
                     + _SEP + _ID, text)
    cands += _all_ids(r"\b(GRN[-/]\d[A-Za-z0-9\-/]*)", text)
    return _vote_id(cands)


def _labelled_date(labels: str, text: str):
    agents._set_date_order(text)
    found = []
    for m in re.finditer(r"(?:" + labels + r")" + _SEP + agents.DATE_PAT, text, re.I):
        d = agents.parse_date(m.group(m.lastindex))
        if d:
            found.append(d)
    return _vote(found)


def _labelled_amount(labels, text: str):
    """labels: label patterns in priority order. The LAST occurrence of the best label wins (totals sit at the bottom)."""
    for lab in labels:
        hits = [agents._num(m.group(1)) for m in re.finditer(r"(?:" + lab + r")" + _SEP + _AMT, text, re.I)]
        hits = [h for h in hits if h]
        if hits:
            return _vote(hits[::-1])         # most common reading; on a tie the LAST one (totals sit at the bottom)
    return None


def _find_vendor(text: str):
    m = re.search(r"\b(?:supplier|vendor|supplied\s*by|sold\s*by|received\s*from)(?:\s*name)?" + _SEP + r"([^\n|]{3,80})",
                  text, re.I)
    if m:
        v = re.sub(r"\s{2,}.*$", "", m.group(1)).strip(" :-.,")
        if re.search(r"[A-Za-z]{3}", v):
            return v
    return None


def regex_fields(text: str, kind: str) -> dict:
    if kind == "po":
        return {
            "vendor_name": _find_vendor(text),
            "po_number": _find_po_number(text, own_label=True),
            "po_date": _labelled_date(r"po\s*date|order\s*date|date\s*of\s*order|date", text),
            "total_amount": _labelled_amount(
                [r"grand\s*total", r"total\s*(?:amount|value|payable)", r"net\s*(?:amount|total)", r"\btotal\b"], text),
        }
    return {
        "po_number": _find_po_number(text, own_label=False),
        "grn_number": _find_grn_number(text),
        "received_date": _labelled_date(
            r"(?:date\s*(?:of\s*)?received|received\s*date|grn\s*date|delivery\s*date|receipt\s*date)|date", text),
        "received_amount": _labelled_amount(
            [r"total\s*(?:value\s*)?received", r"received\s*(?:amount|value)", r"grand\s*total",
             r"total\s*(?:amount|value)", r"\btotal\b"], text),
    }


# ------------------------------------------------------------------ local model for the gaps
_PROMPT = {
    "po": 'Extract the fields of a purchase order. Reply ONLY with JSON using keys: vendor_name (the supplier), '
          'po_number, po_date (YYYY-MM-DD), total_amount (number). Use null for anything not written in the document.\n\n',
    "grn": 'Extract the fields of a goods-received note. Reply ONLY with JSON using keys: po_number (the purchase '
           'order it refers to), grn_number, received_date (YYYY-MM-DD), received_amount (total value received, '
           'number). Use null for anything not written in the document.\n\n',
}
_EMPTY = (None, "", "null")


def _merge_ai(f: dict, ai: dict, text: str) -> dict:
    agents._set_date_order(text)
    amounts = {round(n, 2) for n in (agents._num(x) for x in agents._AMT_ANY.findall(text)) if n}
    text_dates = {agents.parse_date(d) for d in re.findall(agents.DATE_PAT, text, re.I)} - {None}
    for k, v in ai.items():
        if k not in f or f[k] is not None or v in _EMPTY:
            continue
        if k in ("vendor_name", "po_number", "grn_number"):
            v = str(v).strip()
            if agents._token_found(v, text):                      # a value the model made up is dropped
                f[k] = v
        elif k in ("total_amount", "received_amount"):
            n = agents._num(v)
            if n is not None and round(n, 2) in amounts:
                f[k] = n
        else:                                                      # dates
            d = agents.parse_date(v)
            if d is not None and d in text_dates:
                f[k] = d
    return f


def extract(text: str, kind: str):
    """Returns (fields, method). Fields not found are None. Dates are date objects."""
    text = re.sub(r"(?<=[A-Za-z])-\s+(?=\d)", "-", text)     # OCR often reads "PO-903" as "PO- 903"
    f = regex_fields(text, kind)
    method = "regex"
    if text.strip() and any(f[k] is None for k in KINDS[kind]):
        ai = agents.llm(_PROMPT[kind] + text[:4000] + "\nJSON:", as_json=True)
        if isinstance(ai, dict):
            f = _merge_ai(f, ai, text)
            method = "regex+llm"
    return f, method
