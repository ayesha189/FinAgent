"""Upload validation (step 1): extension whitelist, size cap, content sniffing."""
import os, re, uuid
from datetime import datetime
from fastapi import HTTPException, UploadFile

INVOICE_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".eml"}
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "10"))
MAX_BYTES = MAX_UPLOAD_MB * 1024 * 1024
CHUNK = 1024 * 1024

_MAGIC = {
    ".png": lambda d: d.startswith(b"\x89PNG\r\n\x1a\n"),
    ".jpg": lambda d: d.startswith(b"\xff\xd8\xff"),
    ".jpeg": lambda d: d.startswith(b"\xff\xd8\xff"),
    ".pdf": lambda d: b"%PDF-" in d[:1024],
}


def _ext(filename: str) -> str:
    return os.path.splitext(os.path.basename(filename or ""))[1].lower()


async def read_upload(file: UploadFile, allowed=INVOICE_EXTS):
    """Returns (bytes, ext). Raises 400 / 413 / 415 with a clear message."""
    ext = _ext(file.filename)
    if ext not in allowed:
        raise HTTPException(415, f"File type '{ext or 'unknown'}' is not allowed. "
                                 f"Allowed: {', '.join(sorted(allowed))}")
    buf = bytearray()
    while True:
        chunk = await file.read(CHUNK)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > MAX_BYTES:  # stop reading as soon as the limit is crossed
            raise HTTPException(413, f"File is too large. Maximum size is {MAX_UPLOAD_MB} MB.")
    data = bytes(buf)
    if not data:
        raise HTTPException(400, "The file is empty.")
    check = _MAGIC.get(ext)
    if check and not check(data):
        raise HTTPException(400, f"File content does not match its '{ext}' extension.")
    if ext in (".txt", ".eml", ".csv") and b"\x00" in data[:8192]:
        raise HTTPException(400, f"File content does not look like a text file ('{ext}').")
    return data, ext


def safe_path(ext: str, folder: str = "uploads") -> str:
    """Server-generated name: the user's filename is never used on disk."""
    os.makedirs(folder, exist_ok=True)
    return f"{folder}/{datetime.utcnow():%Y%m%d%H%M%S}_{uuid.uuid4().hex[:12]}{ext}"


def clean_name(filename: str) -> str:
    """For audit log only (no control characters, length-limited)."""
    return re.sub(r"[^\w.\- ]", "_", os.path.basename(filename or ""))[:80]