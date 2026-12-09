"""Learns a vendor template from invoices that people have already confirmed.

No AI model is used. For each field it looks for the confirmed value in the saved invoice text,
reads the label written just before it ("Grand Total:"), builds a regex from that label, and then
REPLAYS the regex on every sample. A pattern is kept only if it reads the right value from all of them.
The result is only a suggestion: an administrator must activate it.
"""
import re
from datetime import date

import agents

FIELDS = ("invoice_number", "invoice_date", "due_date", "total_amount", "tax_amount", "po_number")
ESSENTIAL = ("invoice_number", "total_amount")      # a suggestion must cover at least these two
MIN_SAMPLES = 3

# What the captured value looks like, by field type.
_CAPTURE = {
    "text": r"([A-Za-z0-9][A-Za-z0-9\-/]*)",
    "amount": r"(\d[\d,.]*)",
    "date": r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{1,2}[ -][A-Za-z]{3,9}[ -,]*\d{2,4}|[A-Za-z]{3,9} \d{1,2}, \d{4})",
}
_GAP = {"text": r"[:\s#.\-]*", "amount": r"[^\d\n]{0,12}", "date": r"[:\s#.\-]*"}
_DATE_OUT = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d %B %Y",
             "%b %d, %Y", "%B %d, %Y", "%d/%m/%y", "%d-%b-%y")


def _kind(field):
    return "date" if field.endswith("_date") else "amount" if field.endswith("_amount") else "text"


def _renderings(field, value):
    """Ways the confirmed value may be printed in the invoice."""
    k = _kind(field)
    if k == "text":
        return [str(value)]
    if k == "amount":
        v = float(value)
        out = [f"{v:,.2f}", f"{v:.2f}", f"{v:,.0f}", f"{v:.0f}"] if v == int(v) else [f"{v:,.2f}", f"{v:.2f}"]
        return list(dict.fromkeys(out))
    return list(dict.fromkeys(value.strftime(f) for f in _DATE_OUT))


def _same(field, expected, got):
    if expected is None:
        return True
    if got is None:
        return False
    if _kind(field) == "amount":
        return abs(float(expected) - float(got)) < 0.01
    return expected == got


def _label_before(line, start):
    """The words just before the value on its line, e.g. 'Grand Total' and the gap up to the value."""
    prefix = line[:start]
    rate = re.search(r"\s*\(?\d+(?:\.\d+)?%\)?[\s:#.\-]*$", prefix)   # "Sales Tax 18%:" -> label "Sales Tax"
    if rate:
        prefix = prefix[:rate.start()]
    m = re.search(r"((?:[A-Za-z][A-Za-z.#()%]*\s+){0,2}[A-Za-z][A-Za-z.#()%]*)[\s:#.\-]*$", prefix)
    if not m:
        return None
    words = m.group(1).split()
    if not (words and sum(len(w) for w in words) >= 2):
        return None
    return words, bool(rate)


def _candidates(field, value, text):
    """Possible patterns for this field, built from where the value appears in one sample."""
    k, out = _kind(field), []
    for shown in _renderings(field, value):
        pat = r"(?<![A-Za-z0-9\-/])" + re.escape(shown) + r"(?![A-Za-z0-9\-/]|[.,]\d)"
        for line in text.splitlines():
            for m in re.finditer(pat, line, re.I):
                got = _label_before(line, m.start())
                if not got:
                    continue
                words, rate = got
                label = r"\s+".join(re.escape(w) for w in words)
                skip = r"(?:\s*\(?\d+(?:\.\d+)?%\)?)?" if rate else ""   # the printed rate may change
                out.append(r"(?<![A-Za-z])" + label + skip + _GAP[k] + _CAPTURE[k])
    return list(dict.fromkeys(out))


def _read(field, pattern, name, text):
    got = agents.template_fields(text + "\n" + name, [{"vendor_name": name, "patterns": {field: pattern}}])
    return got.get(field)


def learn_template(vendor_name, samples):
    """samples: [{"text": str, "fields": {field: confirmed value}}, ...] (newest first).
    Returns {"patterns": {...}, "samples": n} or None when the samples do not agree."""
    name = (vendor_name or "").strip()
    samples = [s for s in samples if s.get("text") and s["text"].strip()]
    if not name or len(samples) < MIN_SAMPLES:
        return None
    if any(name.lower() not in s["text"].lower() for s in samples):
        return None                                  # the template would not apply to these invoices

    patterns = {}
    for field in FIELDS:
        confirmed = [s["fields"].get(field) for s in samples]
        if any(v in (None, "") for v in confirmed):  # optional fields must be present on every sample
            continue
        found = None
        for cand in _candidates(field, confirmed[0], samples[0]["text"]):
            try:
                re.compile(cand)
            except re.error:
                continue
            if all(_same(field, v, _read(field, cand, name, s["text"])) for v, s in zip(confirmed, samples)):
                found = cand
                break
        if found and len(found) <= 200:
            patterns[field] = found
    if not all(f in patterns for f in ESSENTIAL):
        return None
    return {"patterns": patterns, "samples": len(samples)}


# ---------------------------------------------------------------- Pattern from a highlighted value
def pattern_from_selection(field, selected, text, vendor_name="", start=None):
    """The administrator highlighted a value in the sample text. Build the pattern for it.
    Returns (pattern, value_read). Raises ValueError with a plain-language message when no safe pattern exists."""
    if field not in FIELDS:
        raise ValueError("Unknown field.")
    sel = (selected or "").strip()
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not sel:
        raise ValueError("Highlight the value in the invoice text first.")
    if "\n" in sel or len(sel) > 60:
        raise ValueError("Highlight only the value itself (for example AT-1042), not a whole line.")
    k = _kind(field)
    agents._set_date_order(text)
    if k == "amount":
        expected = agents._num(sel)
        if expected is None:
            raise ValueError("That is not a number. Highlight only the amount, for example 23,600.00.")
    elif k == "date":
        expected = agents.parse_date(sel)
        if expected is None:
            raise ValueError("That is not a date I can read. Highlight only the date, for example 15/03/2026.")
    else:
        expected = sel
    name = (vendor_name or "").strip() or "Sample Vendor"

    # Lines that contain the value; the line the person highlighted comes first.
    lines, pos, first = [], 0, None
    for i, line in enumerate(text.split("\n")):
        lines.append(line)
        if start is not None and pos <= start <= pos + len(line):
            first = i
        pos += len(line) + 1
    order = ([first] if first is not None and text[start:start + len(selected or "")].strip() == sel else []) \
        + [i for i in range(len(lines)) if i != first]

    pat = r"(?<![A-Za-z0-9\-/])" + re.escape(sel) + r"(?![A-Za-z0-9\-/]|[.,]\d)"
    cands, saw_label = [], False
    for i in order:
        line = lines[i]
        for m in re.finditer(pat, line, re.I):
            got = _label_before(line, m.start())
            if not got:
                continue
            saw_label = True
            words, rate = got
            label = r"\s+".join(re.escape(w) for w in words)
            skip = r"(?:\s*\(?\d+(?:\.\d+)?%\)?)?" if rate else ""
            body = r"(?<![A-Za-z])" + label + skip + _GAP[k] + _CAPTURE[k]
            if re.match(r"\s*" + label, line, re.I):      # label starts the line: the stricter rule first
                cands.append(r"(?m)^[ \t]*" + label + skip + _GAP[k] + _CAPTURE[k])
            cands.append(body)
    if not saw_label:
        raise ValueError("I could not find a label before this value (like 'Total:' or 'Invoice No'). "
                         "Pick a value that has a label just before it on the same line.")
    for cand in dict.fromkeys(cands):
        if len(cand) > 200:
            continue
        try:
            re.compile(cand)
        except re.error:
            continue
        got_value = _read(field, cand, name, text)
        if _same(field, expected, got_value):
            return cand, str(got_value)
    raise ValueError("I could not build a rule that reads this value reliably (the same label is probably used "
                     "for more than one value). Try a different value or use the advanced patterns.")
