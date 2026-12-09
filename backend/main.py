import os, re, json, hashlib, secrets
from datetime import date, datetime, timedelta
from contextlib import asynccontextmanager
from typing import Optional, Literal
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, text
from sqlalchemy.orm import Session
from fastapi_mail import FastMail, MessageSchema, ConnectionConfig, MessageType
import audit
import uuid
import uploads
import agents
import po_grn_extract
import template_learning
import reporting
from database import Base, engine, get_db, SessionLocal
from models import *
from security import (FO, ADMIN, AUDITOR, hash_password, check_password,
                      create_token, current_user, require)

DEFAULT_SETTINGS = {"approval_limit": 500000, "risk_limit": 40,
                    "high_amount": 100000, "ocr_confidence_min": 0.6, "po_required_above": 50000}


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    with engine.begin() as conn:   # create_all does not add new columns to an existing table
        conn.execute(text("ALTER TABLE complaints ADD COLUMN IF NOT EXISTS status VARCHAR(10) NOT NULL DEFAULT 'open'"))
        conn.execute(text("ALTER TABLE complaints ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE invoices ADD COLUMN IF NOT EXISTS document_text TEXT"))
        conn.execute(text("ALTER TABLE vendor_templates ADD COLUMN IF NOT EXISTS source VARCHAR(10) NOT NULL DEFAULT 'admin'"))
        conn.execute(text("ALTER TABLE vendor_templates ADD COLUMN IF NOT EXISTS status VARCHAR(12) NOT NULL DEFAULT 'ready'"))
        conn.execute(text("ALTER TABLE vendor_templates ADD COLUMN IF NOT EXISTS learned_from INTEGER"))
    with SessionLocal() as db:
        # First-time users are created ONLY if SEED_PASSWORD is set (no passwords are kept in code).
        seed_pw = os.getenv("SEED_PASSWORD")
        if not db.query(User).first() and seed_pw:
            for name, email, role in [
                ("Ayesha Rauf", os.getenv("ADMIN_EMAIL", "admin@gmail.com"), ADMIN),
                ("Aqsa Ishaq", os.getenv("OFFICER_EMAIL", "officer@gmail.com"), FO),
                ("Auditor", os.getenv("AUDITOR_EMAIL", "auditor@gmail.com"), AUDITOR)]:
                db.add(User(name=name, email=email, password_hash=hash_password(seed_pw), role=role))
        for k, v in DEFAULT_SETTINGS.items():
            if not db.get(Setting, k):
                db.add(Setting(key=k, value=v))
        tidy_unmatched_ledger(db)   # one-time cleanup of duplicate rows from earlier uploads
        db.commit()
    yield


app = FastAPI(title="FinAgent Backend", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:5173",
        os.getenv("FRONTEND_URL", "http://localhost:3000").rstrip("/"),
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(reporting.router)


def get_settings(db):
    s = dict(DEFAULT_SETTINGS)
    s.update({r.key: r.value for r in db.query(Setting).all()})
    return s


def get_or_create_vendor(db, name):
    v = db.query(Vendor).filter(Vendor.name.ilike(name)).first()
    if not v:
        v = Vendor(name=name)
        db.add(v)
        db.flush()
    return v


def row(obj):
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


@app.get("/")
def home():
    return {"service": "FinAgent API", "status": "running", "version": "1.0.0"}


@app.get("/health/ollama")
def health_ollama():
    return agents.ollama_status()


@app.get("/db-test")
def db_test(db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    return {"db": db.execute(text("SELECT 1")).scalar()}


# =============================================================== AUTH (UC-1)
class LoginIn(BaseModel):
    email: Optional[str] = None
    username: Optional[str] = None   # frontend may send either name
    password: str


@app.post("/auth/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    ident = (body.email or body.username or "").strip().lower()
    user = db.query(User).filter(User.email == ident).first()
    if not user or not check_password(body.password, user.password_hash):
        raise HTTPException(401, "Invalid email or password")
    if user.status != "active":
        raise HTTPException(403, {"code": user.status})
    audit.log(db, user.id, "login", "user", user.id)
    return {"access_token": create_token(user), "token_type": "bearer", "role": user.role, "name": user.name}


# Plain ASCII emails only: no emojis, spaces or look-alike characters.
EMAIL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._%+-]{0,62}[A-Za-z0-9])?@"
                      r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*"
                      r"\.[A-Za-z]{2,}$")


def valid_email(v: str) -> str:
    v = (v or "").strip().lower()
    if len(v) > 150 or ".." in v or not EMAIL_RE.fullmatch(v):
        raise ValueError("Please enter a valid email address (letters, numbers and . _ % + - only)")
    return v


def valid_name(v: str) -> str:
    v = " ".join((v or "").split())
    if len(v) < 2 or len(v) > 100:
        raise ValueError("Name must be between 2 and 100 characters")
    if not v[0].isalpha() or any(not (c.isalpha() or c in " .'-") for c in v):
        raise ValueError("Name can contain only letters, spaces and . ' -")
    return v


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    email: str
    password: str = Field(min_length=8)
    role: Literal["finance_officer", "auditor"]   # administrators are created only by an admin

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return valid_name(v)

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return valid_email(v)

    @field_validator("password")
    @classmethod
    def _password(cls, v):
        if len(v.encode()) > 72:
            raise ValueError("Password is too long (72 bytes at most)")
        if not v.strip():
            raise ValueError("Password cannot be blank")
        return v


NTN_PATTERN = re.compile(r"^[0-9-]{7,15}$")


@app.post("/auth/register", status_code=201)
def register(b: RegisterIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == b.email).first():
        raise HTTPException(409, "An account with this email already exists")
    nu = User(name=b.name, email=b.email, password_hash=hash_password(b.password),
              role=b.role, status="pending")
    db.add(nu)
    db.commit()
    audit.log(db, nu.id, "register", "user", nu.id, f"requested role={b.role}")

    # Tell every active administrator (read from the database, not from the code)
    admin_emails = [a.email for a in db.query(User)
                    .filter(User.role == ADMIN, User.status == "active").all()]
    if admin_emails:
        background.add_task(send_admin_notice_email, admin_emails, nu.name, nu.email, nu.role)
    return {"ok": True}

class ComplaintIn(BaseModel):
    name: str
    email: str
    recipient: Literal["admin", "ayesha", "both"]
    message: str = Field(min_length=1, max_length=5000)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return valid_name(v)

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return valid_email(v)

    @field_validator("message")
    @classmethod
    def _message(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("Message cannot be blank")
        return v


def complaint_out(c):
    return {"complaint_id": c.id, "name": c.name, "email": c.email, "recipient": c.recipient,
            "message": c.message, "created_at": c.created_at.isoformat() + "Z",
            "status": c.status,
            "resolved_at": c.resolved_at.isoformat() + "Z" if c.resolved_at else None}


@app.post("/auth/complaints", status_code=201)
def add_complaint(b: ComplaintIn, db: Session = Depends(get_db)):
    # No login needed, so limit repeat messages from one email
    recent = db.query(Complaint).filter(
        Complaint.email == b.email,
        Complaint.created_at > datetime.utcnow() - timedelta(hours=1)).count()
    if recent >= 5:
        raise HTTPException(429, "Too many messages. Please try again later.")
    c = Complaint(**b.model_dump())
    db.add(c); db.commit()
    audit.log(db, None, "create_complaint", "complaint", c.id, c.email)
    return complaint_out(c)


@app.get("/admin/complaints")
def list_complaints(db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    return [complaint_out(c) for c in db.query(Complaint).order_by(Complaint.id.desc()).all()]


class ComplaintStatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["open", "resolved"]


def _complaint_label(c):
    """Short text for the audit log, kept even after the complaint row is deleted."""
    first = c.message.strip().splitlines()[0][:80] if c.message.strip() else ""
    return f"{c.email} | {first}"


@app.patch("/admin/complaints/{cid}")
def set_complaint_status(cid: int, b: ComplaintStatusIn, db: Session = Depends(get_db),
                         u: User = Depends(require(ADMIN))):
    c = db.get(Complaint, cid)
    if not c:
        raise HTTPException(404, "Complaint not found")
    c.status = b.status
    c.resolved_at = datetime.utcnow() if b.status == "resolved" else None
    db.commit()
    audit.log(db, u.id, "resolve_complaint" if b.status == "resolved" else "reopen_complaint",
              "complaint", cid, _complaint_label(c))
    return complaint_out(c)


@app.delete("/admin/complaints/{cid}")
def delete_complaint(cid: int, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    c = db.get(Complaint, cid)
    if not c:
        raise HTTPException(404, "Complaint not found")
    if c.status != "resolved":
        raise HTTPException(409, "Mark the complaint as resolved before deleting it")
    label = _complaint_label(c)
    db.delete(c)
    db.commit()
    audit.log(db, u.id, "delete_complaint", "complaint", cid, label)
    return {"ok": True}

class ResetRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str


class ResetCompleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str
    password: str = Field(min_length=8, max_length=72)


async def send_reset_email(to_email: str, name: str, token: str):
    link = os.getenv("FRONTEND_URL", "http://localhost:3000") + f"/reset-password?token={token}"
    body = (f"Hello {name},\n\n"
            f"We received a request to reset your FinAgent password.\n"
            f"Click the link below to choose a new password. It works once and expires in 30 minutes.\n\n"
            f"{link}\n\n"
            f"If you did not ask for this, you can ignore this email. Your password will not change.\n\n"
            f"Regards,\nFinAgent Team")
    await _send_mail([to_email], "Reset your FinAgent password", body, "password_reset", "System: password reset request")


@app.post("/auth/password-reset/request")
def password_reset_request(b: ResetRequestIn, background: BackgroundTasks,
                           db: Session = Depends(get_db)):
    email = b.email.strip().lower()
    user = db.query(User).filter(User.email == email, User.status == "active").first()
    if user:
        # Cancel older unused links, then create a new one
        db.query(PasswordResetToken).filter(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used.is_(False)).update({"used": True})
        token = secrets.token_urlsafe(32)
        db.add(PasswordResetToken(
            user_id=user.id,
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=datetime.utcnow() + timedelta(minutes=30)))
        db.commit()
        audit.log(db, user.id, "password_reset_requested", "user", user.id, "reset link emailed")
        background.add_task(send_reset_email, user.email, user.name, token)
    # Same answer whether the account exists or not
    return {"ok": True}


@app.post("/auth/password-reset/complete")
def password_reset_complete(b: ResetCompleteIn, db: Session = Depends(get_db)):
    th = hashlib.sha256(b.token.encode()).hexdigest()
    rt = db.query(PasswordResetToken).filter(PasswordResetToken.token_hash == th).first()
    if not rt or rt.used or rt.expires_at < datetime.utcnow():
        raise HTTPException(400, "This reset link is invalid or expired")
    user = db.get(User, rt.user_id)
    if not user or user.status != "active":
        raise HTTPException(400, "This reset link is invalid or expired")
    user.password_hash = hash_password(b.password)
    rt.used = True
    db.commit()
    audit.log(db, user.id, "password_reset_completed", "user", user.id, "password changed via reset link")
    return {"ok": True}


@app.get("/auth/me")
def me(user: User = Depends(current_user)):
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.role}


# =============================================================== ADMIN (UC-7)
def _check_password(v: str) -> str:
    if len(v.encode()) > 72:
        raise ValueError("Password is too long (72 bytes at most)")
    if not v.strip():
        raise ValueError("Password cannot be blank")
    return v


class UserIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    email: str
    password: str = Field(min_length=8)
    role: Literal["finance_officer", "administrator", "auditor"]

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return valid_name(v)

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return valid_email(v)

    @field_validator("password")
    @classmethod
    def _password(cls, v):
        return _check_password(v)


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    role: Optional[str] = None
    status: Optional[str] = None
    password: Optional[str] = Field(default=None, min_length=8)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return valid_name(v) if v is not None else v

    @field_validator("password")
    @classmethod
    def _password(cls, v):
        return _check_password(v) if v is not None else v


@app.get("/admin/users")
def list_users(db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    return [{k: v for k, v in row(x).items() if k != "password_hash"} for x in db.query(User).all()]


@app.post("/admin/users")
def create_user(b: UserIn, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    if b.role not in (FO, ADMIN, AUDITOR):
        raise HTTPException(400, "role must be finance_officer, administrator or auditor")
    if db.query(User).filter(User.email == b.email.lower()).first():
        raise HTTPException(400, "Email already exists")
    nu = User(name=b.name, email=b.email.lower(), password_hash=hash_password(b.password), role=b.role)
    db.add(nu); db.commit()
    audit.log(db, u.id, "create_user", "user", nu.id, f"role={b.role}")
    return {"id": nu.id}


@app.patch("/admin/users/{uid}")
def patch_user(uid: int, b: UserPatch, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    t = db.get(User, uid)
    if not t:
        raise HTTPException(404, "User not found")
    if b.role is not None and b.role not in (FO, ADMIN, AUDITOR):
        raise HTTPException(400, "role must be finance_officer, administrator or auditor")
    if b.status is not None and b.status not in ("active", "blocked", "pending", "rejected"):
        raise HTTPException(400, "status must be active, blocked, pending or rejected")
    removes_admin = t.role == ADMIN and t.status == "active" and (
        (b.status is not None and b.status != "active") or (b.role is not None and b.role != ADMIN))
    if removes_admin and db.query(User).filter(User.role == ADMIN, User.status == "active").count() <= 1:
        raise HTTPException(409, "Cannot remove the last active administrator")
    for f in ("name", "role", "status"):
        if getattr(b, f) is not None:
            setattr(t, f, getattr(b, f))
    if b.password:
        t.password_hash = hash_password(b.password)
    db.commit()
    audit.log(db, u.id, "update_user", "user", uid, b.model_dump_json(exclude={"password"}))
    return {"ok": True}


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]
    role: Optional[Literal["finance_officer", "auditor"]] = None
    reason: Optional[str] = Field(default=None, max_length=500)


@app.get("/admin/registrations")
def list_registrations(status: Optional[str] = None,
                       db: Session = Depends(get_db),
                       u: User = Depends(require(ADMIN))):
    q = db.query(User).filter(User.status.in_(["pending", "active", "rejected"]))
    if status in ("pending", "active", "rejected"):
        q = q.filter(User.status == status)
    users = q.order_by(User.id.desc()).all()
    return [{"user_id": x.id, "name": x.name, "email": x.email, "role": x.role,
             "status": x.status,
             "created_at": x.created_at.isoformat() + "Z"} for x in users]


def _mail_conf():
    return ConnectionConfig(
        MAIL_USERNAME=os.getenv("MAIL_USERNAME", ""),
        MAIL_PASSWORD=os.getenv("MAIL_PASSWORD", ""),
        MAIL_FROM=os.getenv("MAIL_FROM", ""),
        MAIL_SERVER=os.getenv("MAIL_SERVER", "smtp.gmail.com"),
        MAIL_PORT=int(os.getenv("MAIL_PORT", "587")),
        MAIL_STARTTLS=True,
        MAIL_SSL_TLS=False,
        USE_CREDENTIALS=True,
    )


async def _send_mail(recipients: list, subject: str, body: str, kind: str = "other", by: Optional[str] = None):
    """One place that sends mail. A failure never blocks the request; every attempt is saved in email_logs."""
    status, error = "sent", None
    try:
        message = MessageSchema(subject=subject, recipients=recipients, body=body,
                                subtype=MessageType.plain)
        await FastMail(_mail_conf()).send_message(message)
    except Exception as e:
        status, error = "failed", str(e)[:1000]
        print(f"[mail] could not send email to {recipients}: {e}")
    try:
        with SessionLocal() as db:
            # password reset links work as a login, so their body is never stored
            db.add(EmailLog(kind=kind, recipients=", ".join(recipients)[:500], subject=subject[:200], sent_by=by,
                            body=None if kind == "password_reset" else body, status=status, error=error))
            db.commit()
    except Exception as e:
        print(f"[mail] could not save the email log: {e}")


@app.get("/admin/emails")
def email_log(limit: int = 200, status: Optional[str] = None, db: Session = Depends(get_db),
              u: User = Depends(require(ADMIN))):
    q = db.query(EmailLog)
    if status in ("sent", "failed"):
        q = q.filter(EmailLog.status == status)
    return [{**row(e), "sent_at": e.sent_at.isoformat() + "Z"}
            for e in q.order_by(EmailLog.id.desc()).limit(min(max(limit, 1), 500)).all()]


async def send_decision_email(to_email: str, name: str, decision: str, role: str,
                              reason: Optional[str] = None, by: Optional[str] = None):
    if decision == "approve":
        subject = "Your FinAgent account has been approved"
        body = (f"Hello {name},\n\n"
                f"Your FinAgent registration has been approved. "
                f"You can now sign in as {role.replace('_', ' ').title()}.\n\n"
                f"Regards,\nFinAgent Team")
    else:
        subject = "Your FinAgent registration was not approved"
        reason_line = f"Reason given by the administrator: {reason}\n\n" if reason else ""
        body = (f"Hello {name},\n\n"
                f"Your FinAgent registration was not approved by the administrator.\n\n"
                f"{reason_line}"
                f"Please contact your administrator if you think this is a mistake.\n\n"
                f"Regards,\nFinAgent Team")
    await _send_mail([to_email], subject, body, "registration_decision", by)


async def send_admin_notice_email(admin_emails: list, name: str, email: str, role: str):
    link = os.getenv("FRONTEND_URL", "http://localhost:3000") + "/admin/registrations"
    subject = "New FinAgent registration waiting for approval"
    body = (f"Hello,\n\n"
            f"A new registration is waiting for your approval.\n\n"
            f"Name: {name}\n"
            f"Email: {email}\n"
            f"Requested role: {role.replace('_', ' ').title()}\n\n"
            f"Review it here: {link}\n\n"
            f"Regards,\nFinAgent System")
    await _send_mail(admin_emails, subject, body, "admin_notice", f"System: new registration by {name}")


@app.patch("/admin/registrations/{uid}")
def decide_registration(uid: int, b: DecisionBody, background: BackgroundTasks,
                        db: Session = Depends(get_db),
                        u: User = Depends(require(ADMIN))):
    t = db.get(User, uid)
    if not t or t.status != "pending":
        raise HTTPException(404, "No pending registration with this id")
    if b.decision == "approve":
        if b.role:
            t.role = b.role
        t.status = "active"
    else:
        t.status = "rejected"
    db.commit()
    reason = b.reason.strip() if (b.decision == "reject" and b.reason and b.reason.strip()) else None
    detail = f"{t.email} | reason: {reason}" if reason else t.email
    audit.log(db, u.id, f"registration_{b.decision}", "user", uid, detail)
    background.add_task(send_decision_email, t.email, t.name, b.decision, t.role, reason, f"Admin: {u.name}")
    return {"user_id": uid, "status": t.status}


@app.get("/admin/settings")
def read_settings(db: Session = Depends(get_db), u: User = Depends(require(ADMIN, FO))):
    return get_settings(db)


@app.put("/admin/settings")
def update_settings(b: dict, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    for k, v in b.items():
        if k not in DEFAULT_SETTINGS:
            raise HTTPException(400, f"Unknown setting: {k}")
        s = db.get(Setting, k) or Setting(key=k, value=0)
        s.value = float(v)
        db.add(s)
    db.commit()
    audit.log(db, u.id, "update_settings", "settings", None, json.dumps(b))
    return get_settings(db)


class VendorIn(BaseModel):
    name: str
    tax_number: Optional[str] = None
    contact_email: Optional[str] = None
    blacklisted: bool = False


@app.get("/admin/vendors")
def list_vendors(db: Session = Depends(get_db), u: User = Depends(require(ADMIN, FO))):
    return [row(v) for v in db.query(Vendor).all()]


@app.post("/admin/vendors")
def add_vendor(b: VendorIn, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    name = (b.name or "").strip()
    ntn = (b.tax_number or "").strip()
    email = (b.contact_email or "").strip().lower()

    # All three fields are required
    if not name or not ntn or not email:
        raise HTTPException(422, "Vendor name, NTN and accounts email are all required")
    if not NTN_PATTERN.match(ntn):
        raise HTTPException(422, "Please enter a valid NTN, for example 1234567-8")
    if len(email) > 150 or not EMAIL_RE.match(email):
        raise HTTPException(422, "Please enter a valid accounts email")

    # No duplicates: name and email are compared ignoring upper/lower case
    if db.query(Vendor).filter(func.lower(Vendor.name) == name.lower()).first():
        raise HTTPException(409, "A vendor with this name already exists")
    if db.query(Vendor).filter(Vendor.tax_number == ntn).first():
        raise HTTPException(409, "A vendor with this NTN already exists")
    if db.query(Vendor).filter(func.lower(Vendor.contact_email) == email).first():
        raise HTTPException(409, "A vendor with this email already exists")

    v = Vendor(name=name, tax_number=ntn, contact_email=email, blacklisted=b.blacklisted)
    db.add(v); db.commit()
    audit.log(db, u.id, "create_vendor", "vendor", v.id, name)
    return row(v)


@app.patch("/admin/vendors/{vid}")
def patch_vendor(vid: int, b: dict, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    v = db.get(Vendor, vid)
    if not v:
        raise HTTPException(404, "Vendor not found")

    if "tax_number" in b:
        ntn = str(b["tax_number"] or "").strip()
        if not NTN_PATTERN.match(ntn):
            raise HTTPException(422, "Please enter a valid NTN, for example 1234567-8")
        if db.query(Vendor).filter(Vendor.tax_number == ntn, Vendor.id != vid).first():
            raise HTTPException(409, "A vendor with this NTN already exists")
        b["tax_number"] = ntn
    if "contact_email" in b:
        email = str(b["contact_email"] or "").strip().lower()
        if len(email) > 150 or not EMAIL_RE.match(email):
            raise HTTPException(422, "Please enter a valid accounts email")
        if db.query(Vendor).filter(func.lower(Vendor.contact_email) == email, Vendor.id != vid).first():
            raise HTTPException(409, "A vendor with this email already exists")
        b["contact_email"] = email
    if "blacklisted" in b and not isinstance(b["blacklisted"], bool):
        raise HTTPException(422, "blacklisted must be true or false")

    for k in ("tax_number", "contact_email", "blacklisted"):
        if k in b:
            setattr(v, k, b[k])
    db.commit()
    audit.log(db, u.id, "update_vendor", "vendor", vid, json.dumps(b))
    return row(v)


TEMPLATE_FIELDS = ("invoice_number", "invoice_date", "due_date", "total_amount", "tax_amount", "po_number")


def load_templates(db):
    """Active vendor templates as plain dicts (agents never touch the database)."""
    return [{"vendor_name": t.vendor_name, "patterns": json.loads(t.patterns)}
            for t in db.query(VendorTemplate).filter(VendorTemplate.active.is_(True)).all()]


class TemplateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor_name: str = Field(min_length=2, max_length=200)
    patterns: dict[str, str]
    active: bool = True


def check_patterns(patterns: dict):
    """Same rules for saving and for testing a template."""
    for k, pat in patterns.items():
        if k not in TEMPLATE_FIELDS:
            raise HTTPException(422, f"Unknown field '{k}'. Allowed: {', '.join(TEMPLATE_FIELDS)}")
        if len(pat) > 200:
            raise HTTPException(422, f"Pattern for '{k}' is too long (max 200 characters)")
        try:
            rx = re.compile(pat, re.I)
        except re.error as e:
            raise HTTPException(422, f"Pattern for '{k}' is not a valid regex: {e}")
        if rx.groups != 1:
            raise HTTPException(422, f"Pattern for '{k}' must have exactly one capture group ( ... )")


class TemplateTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor_name: str = Field(min_length=2, max_length=200)
    patterns: dict[str, str]
    sample_text: str = Field(min_length=1, max_length=20000)


@app.post("/admin/vendor-templates/test")
def test_template(b: TemplateTestIn, u: User = Depends(require(ADMIN))):
    """Dry run: shows what a template would read from pasted text. Saves nothing."""
    if not b.patterns:
        raise HTTPException(422, "Add at least one field pattern to test")
    check_patterns(b.patterns)
    name = b.vendor_name.strip()
    vendor_found = name.lower() in b.sample_text.lower()
    # The vendor name is appended so each pattern can be checked even when the name is missing from the sample.
    got = agents.template_fields(b.sample_text + "\n" + name, [{"vendor_name": name, "patterns": b.patterns}])
    fields = {k: (str(got[k]) if k in got else None) for k in b.patterns}
    return {"vendor_found": vendor_found, "fields": fields,
            "applies": vendor_found and any(v is not None for v in fields.values())}


class TemplatePickIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor_name: str = Field(default="", max_length=200)
    field: str
    selected: str = Field(min_length=1, max_length=200)
    sample_text: str = Field(min_length=1, max_length=20000)
    start: Optional[int] = Field(default=None, ge=0)


@app.post("/admin/vendor-templates/from-selection")
def template_from_selection(b: TemplatePickIn, u: User = Depends(require(ADMIN))):
    """The administrator highlighted a value in the sample text: build the pattern for it. Saves nothing."""
    if b.field not in TEMPLATE_FIELDS:
        raise HTTPException(422, f"Unknown field '{b.field}'")
    try:
        pattern, value = template_learning.pattern_from_selection(
            b.field, b.selected, b.sample_text, b.vendor_name, b.start)
    except ValueError as e:
        raise HTTPException(422, str(e))
    check_patterns({b.field: pattern})
    return {"field": b.field, "pattern": pattern, "value": value}


@app.post("/admin/vendor-templates/read-sample")
async def template_read_sample(file: UploadFile = File(...), u: User = Depends(require(ADMIN))):
    """Reads a sample invoice (PDF, image, text or email) so the administrator can highlight values in it.
    Nothing is stored."""
    data, ext = await read_validated(file)
    text, ocr = agents.read_text("sample" + ext, data)
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise HTTPException(422, "No text could be read from this file. Try a clearer file, or paste the text instead.")
    guess = None
    try:
        guess = agents.regex_fields(text).get("vendor_name")
    except Exception:
        pass
    return {"text": text[:20000], "ocr_used": ocr, "vendor_guess": guess}


def maybe_suggest_template(db, inv, user_id):
    """After an approval: if this vendor has no template yet and enough confirmed invoices agree on a layout,
    store a SUGGESTED template. It stays inactive until an administrator activates it. Never breaks the request."""
    try:
        name = (inv.vendor_name or "").strip()
        if not name or inv.vendor_id is None:
            return
        if db.query(VendorTemplate).filter(func.lower(VendorTemplate.vendor_name) == name.lower()).first():
            return                                      # already has a template, a suggestion or a dismissal
        rows = (db.query(Invoice)
                  .filter(Invoice.vendor_id == inv.vendor_id,
                          Invoice.processing_status.in_(["approved", "paid"]),
                          Invoice.document_text.isnot(None),
                          Invoice.confidence_score >= get_settings(db)["ocr_confidence_min"])
                  .order_by(Invoice.id.desc()).limit(5).all())
        if len(rows) < template_learning.MIN_SAMPLES:
            return
        learned = template_learning.learn_template(name, [
            {"text": r.document_text, "fields": {k: getattr(r, k) for k in TEMPLATE_FIELDS}} for r in rows])
        if not learned:
            return
        t = VendorTemplate(vendor_name=name, patterns=json.dumps(learned["patterns"]), active=False,
                           source="system", status="suggested", learned_from=learned["samples"])
        db.add(t)
        db.commit()
        audit.log(db, user_id, "suggest_vendor_template", "vendor_template", t.id,
                  f"system suggestion for {name}, learned from {learned['samples']} invoices, "
                  f"fields={sorted(learned['patterns'])}")
    except Exception as e:                              # learning is a bonus: never block an approval
        db.rollback()
        print(f"[template learning] skipped: {e}")


def _suggestion(db, tid):
    t = db.get(VendorTemplate, tid)
    if not t or t.status != "suggested":
        raise HTTPException(404, "No suggested template with this id")
    return t


@app.post("/admin/vendor-templates/{tid}/activate")
def activate_template(tid: int, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    t = _suggestion(db, tid)
    t.status, t.active, t.updated_at = "ready", True, datetime.utcnow()
    db.commit()
    audit.log(db, u.id, "activate_vendor_template", "vendor_template", t.id, t.vendor_name)
    return {**row(t), "patterns": json.loads(t.patterns)}


@app.post("/admin/vendor-templates/{tid}/dismiss")
def dismiss_template(tid: int, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    t = _suggestion(db, tid)
    t.status, t.active, t.updated_at = "dismissed", False, datetime.utcnow()
    db.commit()
    audit.log(db, u.id, "dismiss_vendor_template", "vendor_template", t.id, t.vendor_name)
    return {"ok": True}


@app.get("/admin/vendor-templates")
def list_templates(db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    return [{**row(t), "patterns": json.loads(t.patterns)}
            for t in db.query(VendorTemplate).order_by(VendorTemplate.id).all()]


@app.put("/admin/vendor-templates")
def save_template(b: TemplateIn, db: Session = Depends(get_db), u: User = Depends(require(ADMIN))):
    name = b.vendor_name.strip()
    if not b.patterns:
        raise HTTPException(422, "At least one field pattern is required")
    check_patterns(b.patterns)
    t = db.query(VendorTemplate).filter(func.lower(VendorTemplate.vendor_name) == name.lower()).first()
    if not t:
        t = VendorTemplate(vendor_name=name, source="admin")
        db.add(t)
    t.patterns = json.dumps(b.patterns)
    t.active = b.active
    t.status = "ready"          # saved by an administrator (this also approves a system suggestion)
    t.updated_at = datetime.utcnow()
    db.commit()
    audit.log(db, u.id, "save_vendor_template", "vendor_template", t.id,
              f"{name}, fields={sorted(b.patterns)}, active={b.active}")
    return {**row(t), "patterns": b.patterns}


# =============================================================== PO / GRN / LEDGER (master data)
class POIn(BaseModel):
    vendor_name: str = Field(min_length=1, max_length=200)
    po_number: str = Field(min_length=1, max_length=50)
    po_date: Optional[date] = None
    total_amount: float = Field(gt=0, allow_inf_nan=False)

    @field_validator("vendor_name", "po_number")
    @classmethod
    def _strip(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("This field cannot be blank")
        return v



class GRNIn(BaseModel):
    po_number: str = Field(min_length=1, max_length=50)
    grn_number: str = Field(min_length=1, max_length=50)
    received_date: Optional[date] = None
    received_amount: float = Field(gt=0, allow_inf_nan=False)

    @field_validator("po_number", "grn_number")
    @classmethod
    def _strip(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("This field cannot be blank")
        return v

class LedgerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_date: date
    entry_type: Literal["revenue", "expense"]
    category: str = Field(default="general", min_length=1, max_length=50)
    # The type (revenue / expense) carries the direction, so the amount is always positive.
    amount: float = Field(gt=0, allow_inf_nan=False, description="Must be greater than zero")

    @field_validator("category")
    @classmethod
    def _category(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("Category cannot be blank")
        return v

def rematch_for_po(db, po, user_id, trigger):
    """A PO or GRN was just added. Re-run ONLY the three-way match for invoices that are waiting in review
    and carry this PO number (latest match missing_po / missing_grn / mismatch). Every new match result
    is written to the audit log.
    AUTO-APPROVE: if the invoice was sent to review ONLY because of the match (rule R4a) and the match is
    now 'matched', the stored tax and risk results are run through the same arbitration table again
    (SRS Table 8). If that gives 'approved' (tax valid, risk low, amount within the approval limit) the
    invoice is approved and its voucher is issued. Anything else stays in review for the officer.
    Returns a short list of what changed."""
    s = get_settings(db)
    grn = db.query(GoodsReceipt).filter_by(po_id=po.id).order_by(GoodsReceipt.id.desc()).first()
    changed = []
    waiting = db.query(Invoice).filter(Invoice.po_number == po.po_number,
                                       Invoice.processing_status == "pending_review").all()
    for inv in waiting:
        last = db.query(ThreeWayMatch).filter_by(invoice_id=inv.id).order_by(ThreeWayMatch.id.desc()).first()
        dec = db.query(OrchestratorDecision).filter_by(invoice_id=inv.id).order_by(OrchestratorDecision.id.desc()).first()
        if not last or last.match_status not in ("missing_po", "missing_grn", "mismatch", "matched"):
            continue                                   # not a match problem (e.g. utility: not_required)
        only_match = bool(dec and dec.rule_applied == "R4a_match_discrepancy")
        d = {"total_amount": inv.total_amount, "category": inv.category, "po_number": inv.po_number,
             "po_required_above": s["po_required_above"]}
        m = agents.three_way_match(d, row(po), row(grn) if grn else None)
        same = (m["status"], m["po_id"], m["grn_id"]) == (last.match_status, last.po_id, last.grn_id)
        if last.match_status == "matched" and not (same and only_match):
            continue                                   # an already matched invoice is only retried if it is still stuck on R4a
        item = {"invoice_id": inv.id, "invoice_number": inv.invoice_number,
                "old_status": last.match_status, "new_status": m["status"], "auto_approved": False}
        if not same:
            db.add(ThreeWayMatch(invoice_id=inv.id, po_id=m["po_id"], grn_id=m["grn_id"],
                                 match_status=m["status"], discrepancy_amount=m["discrepancy"],
                                 details=m["details"]))
            db.commit()
            audit.log(db, user_id, "auto_rematch", "invoice", inv.id,
                      f"{trigger}; match {last.match_status} -> {m['status']}; {m['details']}")
        elif not (m["status"] == "matched" and only_match):
            continue

        if m["status"] == "matched" and only_match and inv.total_amount:
            t = db.query(TaxDecision).filter_by(invoice_id=inv.id).order_by(TaxDecision.id.desc()).first()
            r = db.query(RiskAssessment).filter_by(invoice_id=inv.id).order_by(RiskAssessment.id.desc()).first()
            if t and r:
                res = {"match": m,
                       "tax": {"status": t.decision_status, "confidence": t.confidence_score,
                               "explanation": t.explanation},
                       "risk": {"flag": r.flag_type, "explanation": r.explanation}}
                rule, action, reason = agents.arbitrate(res, [], inv.total_amount, s["approval_limit"])
                if action == "approved":
                    why = ("PO/GRN were added after processing and the three-way match now agrees. "
                           "Tax valid, risk low, amount within the approval limit.")
                    db.add(OrchestratorDecision(invoice_id=inv.id, rule_applied="R5_auto_approve_rematch",
                                                final_action="approved", reason=why))
                    inv.processing_status = "approved"
                    db.commit()
                    audit.log(db, user_id, "auto_approve_after_rematch", "invoice", inv.id, f"{trigger}; {why}")
                    v = issue_voucher(db, inv, None)
                    audit.log(db, user_id, "voucher_issued", "payment", v["payment_id"], v["voucher_number"])
                    maybe_suggest_template(db, inv, user_id)
                    item["auto_approved"], item["voucher_number"] = True, v["voucher_number"]
        changed.append(item)
    return changed


@app.post("/purchase-orders")
def add_po(b: POIn, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    if db.query(PurchaseOrder).filter_by(po_number=b.po_number).first():
        raise HTTPException(409, f"PO {b.po_number} already exists")
    v = get_or_create_vendor(db, b.vendor_name)
    po = PurchaseOrder(vendor_id=v.id, po_number=b.po_number, po_date=b.po_date, total_amount=b.total_amount)
    db.add(po); db.commit()
    audit.log(db, u.id, "create_po", "purchase_order", po.id, b.po_number)
    rematched = rematch_for_po(db, po, u.id, f"PO {po.po_number} added")
    return {**row(po), "rematched_invoices": rematched}


@app.get("/purchase-orders")
def list_po(db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    out = []
    for p, v in (db.query(PurchaseOrder, Vendor)
                   .join(Vendor, Vendor.id == PurchaseOrder.vendor_id)
                   .order_by(PurchaseOrder.id.desc()).all()):
        d = row(p)
        d["vendor_name"] = v.name
        out.append(d)
    return out


@app.get("/goods-receipts")
def list_grn(db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    out = []
    for g, p in (db.query(GoodsReceipt, PurchaseOrder)
                   .join(PurchaseOrder, PurchaseOrder.id == GoodsReceipt.po_id)
                   .order_by(GoodsReceipt.id.desc()).all()):
        d = row(g)
        d["po_number"] = p.po_number
        out.append(d)
    return out


@app.post("/goods-receipts")
def add_grn(b: GRNIn, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    po = db.query(PurchaseOrder).filter_by(po_number=b.po_number).first()
    if not po:
        raise HTTPException(404, "PO not found")
    if db.query(GoodsReceipt).filter_by(grn_number=b.grn_number).first():
        raise HTTPException(409, f"GRN {b.grn_number} already exists")
    g = GoodsReceipt(po_id=po.id, grn_number=b.grn_number, received_date=b.received_date,
                     received_amount=b.received_amount)
    db.add(g); db.commit()
    audit.log(db, u.id, "create_grn", "goods_receipt", g.id, b.grn_number)
    rematched = rematch_for_po(db, po, u.id, f"GRN {g.grn_number} added to PO {po.po_number}")
    return {**row(g), "rematched_invoices": rematched}


PO_DOC_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".docx", ".txt", ".eml"}


async def extract_po_grn_document(kind: str, file: UploadFile, db: Session, u: User):
    """Reads an uploaded PO / GRN and returns the fields it found. Nothing is saved: the officer checks
    the values on screen and saves them through the normal POST endpoint."""
    data, ext = await read_validated(file, PO_DOC_EXT)
    text, ocr = po_grn_extract.read_document(f"upload{ext}", data)
    fields, method = po_grn_extract.extract(text, kind)
    missing = [k for k in po_grn_extract.KINDS[kind] if fields[k] is None]
    audit.log(db, u.id, f"extract_{kind}", "purchase_order" if kind == "po" else "goods_receipt", None,
              f"file={uploads.clean_name(file.filename)}, method={method}, ocr={ocr}, missing={len(missing)}")
    return {"fields": {k: (v.isoformat() if isinstance(v, date) else v) for k, v in fields.items()},
            "ocr_used": ocr, "method": method, "missing": missing, "text_found": bool(text.strip())}


@app.post("/purchase-orders/extract")
async def extract_po(file: UploadFile = File(...), db: Session = Depends(get_db),
                     u: User = Depends(require(FO, ADMIN))):
    return await extract_po_grn_document("po", file, db, u)


@app.post("/goods-receipts/extract")
async def extract_grn(file: UploadFile = File(...), db: Session = Depends(get_db),
                      u: User = Depends(require(FO, ADMIN))):
    return await extract_po_grn_document("grn", file, db, u)


@app.post("/ledger")
def add_ledger(b: LedgerIn, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    e = LedgerEntry(**b.model_dump(), source="manual")
    db.add(e); db.commit()
    audit.log(db, u.id, "create_ledger_entry", "ledger", e.id, f"{b.entry_type} {b.amount}")
    return row(e)


# =============================================================== PROCESS INVOICE (UC-2, 9, 10, 11, 12)
class InvoiceFields(BaseModel):
    vendor_name: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    due_date: Optional[date] = None
    total_amount: Optional[float] = None
    tax_amount: Optional[float] = None
    po_number: Optional[str] = None
    category: Optional[str] = None


REQUIRED = ("vendor_name", "invoice_number", "total_amount")


def invoice_ready(inv):
    return all(getattr(inv, k) not in (None, "") for k in REQUIRED)


ALLOWED_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".eml"}
MAX_BYTES = 10 * 1024 * 1024
MAGIC = {".pdf": b"%PDF", ".png": b"\x89PNG", ".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".xlsx": b"PK", ".docx": b"PK"}
STATEMENT_EXT = {".csv", ".xlsx", ".pdf", ".png", ".jpg", ".jpeg"}


async def read_validated(file: UploadFile, allowed=ALLOWED_EXT):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in allowed:
        raise HTTPException(400, f"File type '{ext or 'unknown'}' not allowed. Use: {', '.join(sorted(allowed))}")
    data = bytearray()
    while chunk := await file.read(1024 * 1024):
        data.extend(chunk)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "File is larger than 10 MB")
    if not data:
        raise HTTPException(400, "Empty file")
    if ext in MAGIC and not data.startswith(MAGIC[ext]):
        raise HTTPException(400, "File content does not match its extension")
    return bytes(data), ext


@app.post("/invoices/upload")
async def upload_invoice(file: UploadFile = File(...), db: Session = Depends(get_db),
                         u: User = Depends(require(FO))):
    data, ext = await read_validated(file)
    os.makedirs("uploads", exist_ok=True)
    path = os.path.join("uploads", f"{uuid.uuid4().hex}{ext}")   # user ka naam disk par nahi
    with open(path, "wb") as fh:
        fh.write(data)
    doc_text, ocr = agents.read_text(path, data)
    fields, conf, llm_used, method = agents.extract_fields(doc_text, load_templates(db))
    if ocr:
        conf = round(conf * 0.9, 2)
    checks, warnings = agents.verify_fields(fields, doc_text)
    bad_required = [k for k in ("vendor_name", "invoice_number", "total_amount") if checks.get(k) is False]
    # po_number is still read and still verified (a warning is shown), but it must not lower the score:
    # the PO is its own record now and many invoices carry none.
    scored = {k: v for k, v in checks.items() if k != "po_number"}
    if scored:
        conf = round(conf * sum(scored.values()) / len(scored), 2)   # only verified fields count fully
    inv = Invoice(**fields, confidence_score=conf, document_path=path, created_by=u.id,
                  document_text=(doc_text or "")[:20000] or None)
    if fields["vendor_name"]:
        inv.vendor_id = get_or_create_vendor(db, fields["vendor_name"]).id
    ok = invoice_ready(inv) and conf >= get_settings(db)["ocr_confidence_min"] and not bad_required
    inv.processing_status = "extracted" if ok else "manual_queue"
    db.add(inv); db.commit()
    audit.log(db, u.id, "upload_invoice", "invoice", inv.id,
              f"file={os.path.basename(file.filename or '')}, method={method}, ocr={ocr}, "
              f"confidence={conf}, status={inv.processing_status}, warnings={len(warnings)}")
    return {"invoice_id": inv.id, "status": inv.processing_status, "confidence": conf,
            "llm_used": llm_used, "method": method, "ocr_used": ocr,
            "field_checks": checks, "warnings": warnings, "fields": fields}


@app.put("/invoices/{iid}/fields")
def correct_fields(iid: int, b: InvoiceFields, db: Session = Depends(get_db), u: User = Depends(require(FO))):
    inv = db.get(Invoice, iid)
    if not inv or inv.processing_status not in ("manual_queue", "extracted"):
        raise HTTPException(400, "Invoice not found or already processed")
    for k, v in b.model_dump(exclude_none=True).items():
        setattr(inv, k, v)
    if inv.vendor_name:
        inv.vendor_id = get_or_create_vendor(db, inv.vendor_name).id
    if invoice_ready(inv):
        inv.processing_status = "extracted"
    db.commit()
    audit.log(db, u.id, "correct_invoice_fields", "invoice", iid, b.model_dump_json(exclude_none=True))
    return {"invoice_id": iid, "status": inv.processing_status}


def issue_voucher(db, inv, approved_by):
    db.execute(text("SELECT pg_advisory_xact_lock(918274)"))
    n = (db.query(Payment).count() or 0) + 1
    voucher = f"PV-{date.today().year}-{n:05d}"
    path, h = agents.make_payment_file(voucher, inv.vendor_name, inv.invoice_number, inv.total_amount)
    batch = PaymentBatch(batch_hash=h, file_path=path)
    db.add(batch); db.flush()
    pay = Payment(invoice_id=inv.id, batch_id=batch.id, approved_by=approved_by, voucher_number=voucher,
                  payment_date=date.today(), amount=inv.total_amount)
    db.add(pay)
    db.add(LedgerEntry(entry_date=inv.invoice_date or date.today(), entry_type="expense",
                       category=inv.category, amount=inv.total_amount, source=f"invoice:{inv.id}"))
    db.commit()
    return {"payment_id": pay.id, "voucher_number": voucher, "batch_hash": h, "amount": inv.total_amount}


@app.post("/invoices/{iid}/process")
def process_invoice(iid: int, db: Session = Depends(get_db), u: User = Depends(require(FO))):
    inv = db.get(Invoice, iid)
    if not inv or inv.processing_status not in ("extracted", "stuck"):
        raise HTTPException(400, "Invoice not found, or not ready (complete missing fields first)")
    if not inv.total_amount:                           # credit bill: nothing to pay, so no review and no voucher
        reason = "Nothing is payable (total is 0, e.g. a credit balance). Closed without a payment voucher."
        db.add(OrchestratorDecision(invoice_id=inv.id, rule_applied="R0_nothing_payable",
                                    final_action="closed", reason=reason))
        inv.processing_status = "closed"
        db.commit()
        audit.log(db, u.id, "process_invoice", "invoice", inv.id, f"rule=R0_nothing_payable; action=closed; {reason}")
        return {"invoice_id": inv.id, "status": "closed", "rule_applied": "R0_nothing_payable",
                "reason": reason, "match": None, "tax": None, "risk": None}
    was_stuck = inv.processing_status == "stuck"
    s = get_settings(db)
    vendor = db.get(Vendor, inv.vendor_id)
    prior = db.query(Invoice).filter(Invoice.vendor_id == inv.vendor_id, Invoice.id != inv.id,
                                     Invoice.processing_status.in_(["approved", "paid", "pending_review", "rejected", "blocked"])).all()
    amounts = [p.total_amount for p in prior if p.total_amount]
    dup_q = db.query(Invoice).filter(Invoice.vendor_id == inv.vendor_id, Invoice.id != inv.id,
                                     Invoice.invoice_number == inv.invoice_number,
                                     # only already-processed invoices count as the "original"; a second upload
                                     # of the same file (still 'extracted') must not flag the first one
                                     Invoice.processing_status.in_(["approved", "paid", "pending_review",
                                                                    "rejected", "blocked", "closed"]))
    if inv.category == "utility":   # the same reference number comes every month, so compare the bill date too
        dup_q = dup_q.filter(Invoice.invoice_date == inv.invoice_date)
    risk_ctx = {
        "duplicate": dup_q.count() > 0,
        "blacklisted": bool(vendor.blacklisted),
        "vendor_avg": sum(amounts) / len(amounts) if amounts else None,
        "vendor_count": len(prior), "high_amount": s["high_amount"], "risk_limit": s["risk_limit"]}
    po = db.query(PurchaseOrder).filter_by(po_number=inv.po_number).first() if inv.po_number else None
    grn = db.query(GoodsReceipt).filter_by(po_id=po.id).order_by(GoodsReceipt.id.desc()).first() if po else None
    d = {"total_amount": inv.total_amount, "tax_amount": inv.tax_amount, "category": inv.category,
         "invoice_date": inv.invoice_date, "po_number": inv.po_number,
         "po_required_above": s["po_required_above"]}
    res, stuck = agents.run_agents(d, row(po) if po else None, row(grn) if grn else None, risk_ctx)
    rule, action, reason = agents.arbitrate(res, stuck, inv.total_amount, s["approval_limit"])
    if was_stuck and action == "stuck":
        action = "human_review"
        reason = f"Retry failed. {reason} The failed agent's checks did not run, verify them manually."

    if "match" in res:
        m = res["match"]
        db.add(ThreeWayMatch(invoice_id=inv.id, po_id=m["po_id"], grn_id=m["grn_id"], match_status=m["status"],
                             discrepancy_amount=m["discrepancy"], details=m["details"]))
    if "tax" in res:
        t = res["tax"]
        db.add(TaxDecision(invoice_id=inv.id, kb_version=agents.KB_VERSION, clause_id=t["clause_id"],
                           tax_rate=t["rate"], tax_amount=inv.tax_amount, confidence_score=t["confidence"],
                           decision_status=t["status"], explanation=t["explanation"]))
    if "risk" in res:
        r = res["risk"]
        db.add(RiskAssessment(invoice_id=inv.id, risk_score=r["score"], flag_type=r["flag"],
                              detection_method=r["method"], explanation=r["explanation"]))
    db.add(OrchestratorDecision(invoice_id=inv.id, rule_applied=rule, final_action=action, reason=reason))
    inv.processing_status = {"approved": "approved", "blocked": "blocked",
                             "human_review": "pending_review", "stuck": "stuck"}[action]
    db.commit()
    audit.log(db, u.id, "process_invoice", "invoice", inv.id,
              f"{'RETRY of stuck invoice; ' if was_stuck else ''}rule={rule}; action={action}; {reason}")
    out = {"invoice_id": inv.id, "status": inv.processing_status, "rule_applied": rule, "reason": reason,
           "match": res.get("match"), "tax": res.get("tax"), "risk": res.get("risk")}
    if action == "approved":
        out["voucher"] = issue_voucher(db, inv, None)
        audit.log(db, u.id, "voucher_issued", "payment", out["voucher"]["payment_id"], out["voucher"]["voucher_number"])
        maybe_suggest_template(db, inv, u.id)
    return out


def invoice_detail(db, inv):
    d = row(inv)
    stamps = (("match", ThreeWayMatch, "matched_at"), ("tax", TaxDecision, "decided_at"),
              ("risk", RiskAssessment, "assessed_at"), ("decision", OrchestratorDecision, "decided_at"))
    latest = {}
    for key, model, col in stamps:
        x = db.query(model).filter_by(invoice_id=inv.id).order_by(model.id.desc()).first()
        latest[key] = (x, getattr(x, col) if x else None)
    decided_at = latest["decision"][1]
    after_rematch = bool(latest["decision"][0] and latest["decision"][0].rule_applied == "R5_auto_approve_rematch")
    for key, _, _ in stamps:
        x, ts = latest[key]
        stale = (key != "decision" and not after_rematch and x and decided_at
                 and (decided_at - ts).total_seconds() > 300)
        d[key] = None if (not x or stale) else row(x)
    p = db.query(Payment).filter_by(invoice_id=inv.id).first()
    if p:
        d["payment"] = row(p)
        d["payment"]["batch_hash"] = db.get(PaymentBatch, p.batch_id).batch_hash
    return d


@app.get("/invoices")
def list_invoices(status: Optional[str] = None, db: Session = Depends(get_db),
                  u: User = Depends(require(FO, ADMIN, AUDITOR))):
    q = db.query(Invoice)
    if status:
        q = q.filter(Invoice.processing_status == status)
    return [row(i) for i in q.order_by(Invoice.id.desc()).all()]


@app.get("/invoices/due-soon")
def due_soon(days: int = 7, db: Session = Depends(get_db),
             u: User = Depends(require(FO, ADMIN))):
    today = date.today()
    q = (db.query(Invoice)
           .filter(Invoice.processing_status.in_(["approved", "pending_review"]),
                   Invoice.due_date.isnot(None),
                   Invoice.due_date <= today + timedelta(days=days))
           .order_by(Invoice.due_date))
    out = []
    for i in q.all():
        d = row(i)
        left = (i.due_date - today).days
        d["days_left"], d["overdue"] = left, left < 0
        out.append(d)
    return out

@app.get("/invoices/no-due-date")
def no_due_date(db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    """Unpaid invoices that carry no due date. They can never show as due soon or overdue, so they get their own list."""
    q = (db.query(Invoice)
           .filter(Invoice.processing_status.in_(["approved", "pending_review"]), Invoice.due_date.is_(None))
           .order_by(Invoice.id.desc()))
    return [row(i) for i in q.all()]


class DueDateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    due_date: date


@app.patch("/invoices/{iid}/due-date")
def set_due_date(iid: int, b: DueDateIn, db: Session = Depends(get_db), u: User = Depends(require(FO))):
    inv = db.get(Invoice, iid)
    if not inv or inv.processing_status not in ("approved", "pending_review"):
        raise HTTPException(400, "Invoice not found, or it is already paid or closed")
    if inv.invoice_date and b.due_date < inv.invoice_date:
        raise HTTPException(422, "Due date cannot be before the invoice date")
    old = inv.due_date.isoformat() if inv.due_date else "none"
    inv.due_date = b.due_date
    db.commit()
    audit.log(db, u.id, "set_due_date", "invoice", inv.id, f"due_date {old} -> {b.due_date.isoformat()}")
    return {"invoice_id": inv.id, "due_date": b.due_date.isoformat()}


@app.get("/invoices/{iid}")
def get_invoice(iid: int, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN, AUDITOR))):
    inv = db.get(Invoice, iid)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    return invoice_detail(db, inv)


# =============================================================== REVIEW FLAGGED (UC-3)
class DecisionIn(BaseModel):
    decision: str   # approve | reject
    reason: Optional[str] = None


@app.get("/review/flagged")
def flagged(db: Session = Depends(get_db), u: User = Depends(require(FO))):
    items = db.query(Invoice).filter_by(processing_status="pending_review").all()
    return [invoice_detail(db, i) for i in items]  # blocked invoices are not listed


@app.post("/review/{iid}/decision")
def review(iid: int, b: DecisionIn, db: Session = Depends(get_db), u: User = Depends(require(FO))):
    inv = db.get(Invoice, iid)
    if not inv or inv.processing_status != "pending_review":
        raise HTTPException(400, "Invoice is not waiting for review")
    if b.decision not in ("approve", "reject"):
        raise HTTPException(400, "decision must be approve or reject")
    if b.decision == "reject" and not b.reason:
        raise HTTPException(400, "A reason is required to reject")
    if b.decision == "approve" and not inv.total_amount:
        raise HTTPException(400, "Nothing is payable on this invoice (total is 0): reject it, or correct the total")
    db.add(Approval(invoice_id=iid, user_id=u.id, decision=b.decision, comments=b.reason))
    inv.processing_status = "approved" if b.decision == "approve" else "rejected"
    db.commit()
    audit.log(db, u.id, f"review_{b.decision}", "invoice", iid, b.reason or "")
    out = {"invoice_id": iid, "status": inv.processing_status}
    if b.decision == "approve":
        out["voucher"] = issue_voucher(db, inv, u.id)
        audit.log(db, u.id, "voucher_issued", "payment", out["voucher"]["payment_id"], out["voucher"]["voucher_number"])
        maybe_suggest_template(db, inv, u.id)
    return out


def batch_integrity(b) -> str:
    """'verified' = file matches the hash stored at voucher time, 'tampered' = file changed,
    'missing' = file is gone or unreadable."""
    try:
        return "verified" if agents.file_hash(b.file_path) == b.batch_hash else "tampered"
    except OSError:
        return "missing"


@app.get("/payments")
def list_payments(db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN, AUDITOR))):
    out = []
    q = (db.query(Payment, PaymentBatch, Invoice)
           .join(PaymentBatch, PaymentBatch.id == Payment.batch_id)
           .join(Invoice, Invoice.id == Payment.invoice_id)
           .order_by(Payment.id.desc()))
    for p, b, i in q.all():
        d = row(p)
        d.update({"batch_hash": b.batch_hash, "integrity": batch_integrity(b),
                  "vendor_name": i.vendor_name, "invoice_number": i.invoice_number})
        out.append(d)
    return out


@app.get("/payments/{pid}")
def payment_info(pid: int, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN, AUDITOR))):
    p = db.get(Payment, pid)
    if not p:
        raise HTTPException(404, "Payment not found")
    b = db.get(PaymentBatch, p.batch_id)
    integrity = batch_integrity(b)
    return {**row(p), "batch_hash": b.batch_hash, "integrity": integrity,
            "hash_still_valid": integrity == "verified"}


@app.get("/payments/{pid}/file")
def payment_file(pid: int, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN))):
    p = db.get(Payment, pid)
    if not p:
        raise HTTPException(404, "Payment not found")
    b = db.get(PaymentBatch, p.batch_id)
    if not os.path.isfile(b.file_path):
        raise HTTPException(404, "Payment file is missing on the server")
    return FileResponse(b.file_path)


# =============================================================== RECONCILIATION (UC-4, 13)
def tidy_unmatched_ledger(db: Session) -> int:
    """Keep at most one 'unmatched_ledger' row per payment (the oldest), and none for a
    payment that already has a bank-linked result (matched / amount_mismatch / ...).
    Returns the number of rows removed."""
    resolved = {pid for (pid,) in db.query(Reconciliation.payment_id)
                .filter(Reconciliation.payment_id.isnot(None),
                        Reconciliation.match_status != "unmatched_ledger").distinct()}
    seen, removed = set(), 0
    for r in (db.query(Reconciliation)
                .filter(Reconciliation.match_status == "unmatched_ledger",
                        Reconciliation.payment_id.isnot(None))
                .order_by(Reconciliation.id).all()):
        if r.payment_id in resolved or r.payment_id in seen:
            db.delete(r)
            removed += 1
        else:
            seen.add(r.payment_id)
    db.flush()
    return removed


@app.post("/reconciliation/upload")
async def reconcile_upload(file: UploadFile = File(...), db: Session = Depends(get_db),
                           u: User = Depends(require(FO))):
    try:
        data, ext = await read_validated(file, STATEMENT_EXT)
    except HTTPException as e:
        audit.log(db, u.id, "upload_rejected", "reconciliation", None,
                  f"file={uploads.clean_name(file.filename)}, reason={e.detail}")
        raise
    bank_rows, notes = agents.parse_statement(ext, data)
    if not bank_rows:
        raise HTTPException(400, "Statement unreadable. " + (" ".join(notes) or
                            "CSV / Excel needs columns date, description and amount (or debit and credit); "
                            "a PDF or scan needs a date and an amount with two decimals on each transaction line."))

    def _key(ref, d, amt, desc):
        d = d.date() if hasattr(d, "date") else d
        return (ref or "", d, round(float(amt), 2), desc or "")

    stored = {_key(t.reference_number, t.transaction_date, t.amount, t.description)
              for t in db.query(BankTransaction).all()}
    total_rows = len(bank_rows)
    bank_rows = [b for b in bank_rows
                 if _key(b["reference"], b["date"], b["amount"], b["description"]) not in stored]
    skipped = total_rows - len(bank_rows)
    if not bank_rows:
        return {"summary": {}, "results": [], "skipped": skipped, "notes": notes,
                "message": f"All {skipped} transaction(s) in this statement were already imported. Nothing new to reconcile."}

    pays = db.query(Payment, Invoice).join(Invoice, Invoice.id == Payment.invoice_id)\
             .filter(Payment.payment_status == "issued").all()
    ledger = [{"id": p.id, "voucher_number": p.voucher_number, "invoice_number": i.invoice_number,
               "amount": p.amount, "date": p.payment_date} for p, i in pays]
    results = agents.reconcile(bank_rows, ledger)
    bank_ids = {}
    paid_ids = []
    for idx, b in enumerate(bank_rows):
        bt = BankTransaction(reference_number=b["reference"], transaction_date=b["date"],
                             amount=b["amount"], description=b["description"])
        db.add(bt); db.flush()
        bank_ids[idx] = bt.id
        reporting.post_bank_credit(db, bt)
    for r in results:
        bank_tx_id = bank_ids.get(r["bank_index"])
        if bank_tx_id is None and r["payment_id"]:
            # Payment with no bank line: record it once, not again on every later statement
            already = db.query(Reconciliation).filter(
                Reconciliation.payment_id == r["payment_id"],
                Reconciliation.bank_transaction_id.is_(None),
                Reconciliation.match_status == r["status"]).first()
            if already:
                continue
        db.add(Reconciliation(payment_id=r["payment_id"], bank_transaction_id=bank_tx_id,
                              match_status=r["status"], discrepancy_amount=r["discrepancy"]))
        if r["status"] == "matched" and r["payment_id"]:
            pay = db.get(Payment, r["payment_id"])
            pay.payment_status = "reconciled"
            inv = db.get(Invoice, pay.invoice_id)
            if inv and inv.processing_status == "approved":
                inv.processing_status = "paid"
                paid_ids.append(inv.id)
    tidy_unmatched_ledger(db)   # one 'not on bank statement' row per payment, not one per upload
    db.commit()
    for iid in paid_ids:
        audit.log(db, u.id, "invoice_paid", "invoice", iid, "matched in bank reconciliation")
    summary = {}
    for r in results:
        summary[r["status"]] = summary.get(r["status"], 0) + 1
    audit.log(db, u.id, "reconcile_statement", "reconciliation", None, json.dumps(summary))
    return {"summary": summary, "results": results, "skipped": skipped, "notes": notes}


@app.get("/reconciliation")
def list_recon(db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN, AUDITOR))):
    out = []
    for r in db.query(Reconciliation).order_by(Reconciliation.id.desc()).all():
        d = row(r)
        d["bank"] = row(db.get(BankTransaction, r.bank_transaction_id)) if r.bank_transaction_id else None
        d["payment"] = row(db.get(Payment, r.payment_id)) if r.payment_id else None
        out.append(d)
    return out


class DisputeIn(BaseModel):
    reconciliation_id: int


@app.post("/reconciliation/dispute-email")
def dispute(b: DisputeIn, db: Session = Depends(get_db), u: User = Depends(require(FO))):
    r = db.get(Reconciliation, b.reconciliation_id)
    if not r or r.match_status == "matched" or not r.payment_id:
        raise HTTPException(400, "No payment-linked mismatch found for this record")
    pay = db.get(Payment, r.payment_id)
    inv = db.get(Invoice, pay.invoice_id)
    bank_amt = abs(db.get(BankTransaction, r.bank_transaction_id).amount) if r.bank_transaction_id else 0.0
    vendor = db.get(Vendor, inv.vendor_id)
    mail = agents.draft_dispute(inv.vendor_name, inv.invoice_number, pay.amount, bank_amt, vendor.contact_email or "")
    audit.log(db, u.id, "draft_dispute_email", "reconciliation", r.id)
    return mail


# =============================================================== AUDIT TRAIL (UC-8)
@app.get("/audit")
def audit_list(limit: int = 100, action: Optional[str] = None, user_id: Optional[int] = None,
               db: Session = Depends(get_db), u: User = Depends(require(AUDITOR, ADMIN))):
    limit = max(1, min(limit, 5000))
    q = db.query(AuditLog)
    if action:
        q = q.filter(AuditLog.action == action)
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    names = {x.id: x.name for x in db.query(User).all()}          # so the auditor sees names, not ids
    out = []
    for a in q.order_by(AuditLog.id.desc()).limit(limit).all():
        d = row(a)
        d["user_name"] = names.get(a.user_id) if a.user_id else None
        out.append(d)
    return out


@app.get("/audit/verify")
def audit_verify(db: Session = Depends(get_db), u: User = Depends(require(AUDITOR, ADMIN))):
    return audit.verify(db)


# ------------------------------------------------------------------ 2) Tax annexure
@app.get("/tax/annexure")
def tax_annexure(min_confidence: float = 0.8, db: Session = Depends(get_db),
                 u: User = Depends(require(AUDITOR, ADMIN, FO))):
    """Latest tax decision per invoice. Only compliant rows with a cited clause and enough confidence
    go into the annexure (SRS FR-CT-08); everything else goes to the manual verification list."""
    pairs = (db.query(TaxDecision, Invoice)
               .join(Invoice, Invoice.id == TaxDecision.invoice_id)
               .order_by(TaxDecision.id.desc()).all())
    seen, included, manual = set(), [], []
    for t, i in pairs:
        if i.id in seen:                       # newest decision only
            continue
        seen.add(i.id)
        conf = t.confidence_score or 0.0
        item = {"invoice_id": i.id, "invoice_number": i.invoice_number, "vendor_name": i.vendor_name,
                "invoice_date": i.invoice_date, "category": i.category, "total_amount": i.total_amount,
                "tax_amount": i.tax_amount, "clause_id": t.clause_id, "rate": t.tax_rate,
                "confidence": round(conf * 100), "status": t.decision_status,
                "explanation": t.explanation, "kb_version": t.kb_version}
        if t.decision_status == "compliant" and t.clause_id and conf >= min_confidence:
            included.append(item)
        else:
            if t.decision_status == "non_compliant":
                item["reason"] = "Tax charged does not match the required rate, so it is not filed."
            elif not t.clause_id:
                item["reason"] = "No verified tax clause is available for this invoice: needs manual review."
            else:
                item["reason"] = (f"Tax-clause confidence is {item['confidence']}%, "
                                  f"below the {round(min_confidence * 100)}% annexure threshold.")
            manual.append(item)
    return {"kb_version": agents.KB_VERSION, "threshold": min_confidence,
            "included": included, "manual": manual}


# ------------------------------------------------------------------ 3) FinBot (conversational query)
class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=300)


def _find_invoice(db, q: str):
    low = q.lower()
    best = None
    for inv in db.query(Invoice).filter(Invoice.invoice_number.isnot(None)).all():
        n = (inv.invoice_number or "").strip().lower()
        if len(n) >= 3 and n in low and (best is None or len(n) > len(best.invoice_number)):
            best = inv                         # the longest matching number wins
    if best:
        return best
    m = re.search(r"(?:invoice|inv)\s*#?\s*(\d{1,9})\b|#(\d{1,9})\b", low)
    return db.get(Invoice, int(m.group(1) or m.group(2))) if m else None


def _invoice_answer(db, inv):
    d = invoice_detail(db, inv)
    total = f"{inv.total_amount:,.2f}" if inv.total_amount is not None else "unknown"
    parts = [f"Invoice {inv.invoice_number or '#' + str(inv.id)} from {inv.vendor_name or 'an unknown supplier'} "
             f"(total {total}) is {inv.processing_status}."]
    if d.get("decision"):
        parts.append(f"Rule {d['decision']['rule_applied']}: {d['decision']['reason']}")
    if d.get("tax"):
        t = d["tax"]
        parts.append(f"Tax: {t['decision_status']}" +
                     (f", clause {t['clause_id']} (knowledge base {t['kb_version']})." if t.get("clause_id")
                      else ", no clause cited."))
    if d.get("risk"):
        r = d["risk"]
        parts.append(f"Risk: score {r['risk_score']} ({r['flag_type']}). {r['explanation']}")
    if d.get("match"):
        parts.append(f"Match: {d['match']['match_status']}. {d['match']['details']}")
    return " ".join(parts), f"Invoice #{inv.id} · stored decision records"


def _list_by_status(db, status):
    items = db.query(Invoice).filter(Invoice.processing_status == status).order_by(Invoice.id.desc()).all()
    names = ", ".join(f"{i.invoice_number or '#' + str(i.id)} ({i.vendor_name or 'unknown'})" for i in items[:5])
    return len(items), names


@app.post("/chat/query")
def chat_query(b: ChatIn, db: Session = Depends(get_db), u: User = Depends(require(FO, ADMIN, AUDITOR))):
    q = b.question.strip()
    low = q.lower()
    audit.log(db, u.id, "chat_query", "chat", None, q[:200])
    NOT_FOUND = {"answer": "Not found in the stored records. Try an invoice number, an audit entry like AUD-12, "
                           "or ask about blocked invoices, items waiting for review, or tax decisions.",
                 "sources": "No matching database record"}

    inv = _find_invoice(db, q)
    if inv:
        text, src = _invoice_answer(db, inv)
        return {"answer": text, "sources": src}

    m = re.search(r"\baud(?:it)?(?:\s*entry)?[\s\-#]*(\d+)", low)
    if m:
        a = db.get(AuditLog, int(m.group(1)))
        if not a:
            return NOT_FOUND
        d = row(a)
        who = db.get(User, a.user_id).name if a.user_id else "the system"
        detail = d.get("details") or d.get("detail") or "no details recorded"
        return {"answer": f"Audit entry AUD-{a.id}: action '{a.action}' by {who}. Details: {detail}",
                "sources": f"Audit log · AUD-{a.id}"}

    if "duplicate" in low:
        n = (db.query(RiskAssessment).filter(RiskAssessment.flag_type == "hard").count())
        return {"answer": f"{n} invoice assessment(s) carry a hard flag (duplicate invoice, duplicate payment "
                          f"or blacklisted vendor).", "sources": "Risk assessments"}

    if "block" in low:
        n, names = _list_by_status(db, "blocked")
        return {"answer": f"{n} invoice(s) are blocked." + (f" Latest: {names}." if n else ""),
                "sources": "Invoices · status blocked"}

    if "review" in low or "flag" in low or "pending" in low:
        n, names = _list_by_status(db, "pending_review")
        return {"answer": f"{n} invoice(s) are waiting for human review." + (f" Latest: {names}." if n else ""),
                "sources": "Invoices · status pending_review"}

    if "tax" in low or "vat" in low or "clause" in low or "annexure" in low:
        rows_ = db.query(TaxDecision.decision_status, func.count(TaxDecision.id)).group_by(TaxDecision.decision_status).all()
        if not rows_:
            return NOT_FOUND
        counts = ", ".join(f"{n} {s}" for s, n in rows_)
        return {"answer": f"Stored tax decisions: {counts}. Knowledge base version in use: {agents.KB_VERSION}.",
                "sources": "Tax decisions"}

    return NOT_FOUND