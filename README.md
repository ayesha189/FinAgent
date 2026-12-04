<div align="center">

<img src="public\finagent_system_logo.jpg" alt="FinAgent" width="170" />

# FinAgent

### Smarter Finance. Clearer Decisions.

An on-premise, multi-agent finance automation platform for invoice processing, tax compliance, risk detection, bank reconciliation and forecasting, with every decision explained and recorded in a tamper-evident audit log.


</div>

---


## About the project

FinAgent automates the repetitive work of a finance department while keeping people in control of the decisions that matter. Documents are read, checked against tax rules and risk signals, matched to records and summarised, and the outcome is presented with the reasoning behind it so that a finance officer can accept, question or override it.

The platform is designed for organisations that cannot send financial data to external services. Language-model processing runs locally, and all records stay on the organisation's own infrastructure.

## Key principles

| Principle | What it means in FinAgent |
|---|---|
| **Explainability** | Every approval, block or flag is accompanied by a plain-language reason, the tax clause relied upon and the rule that determined the outcome. |
| **Verifiability** | Audit records are linked by SHA-256 hashes. Any modification or deletion breaks the chain and is detected on verification. |
| **Data sovereignty** | Local model inference and an on-premise database. No financial data leaves the organisation. |
| **Separation of duties** | Administration, transaction handling and oversight are held by different roles, enforced on the server. |
| **Human control** | High-value, low-confidence or conflicting decisions are routed to a person rather than decided automatically. |

## Roles and capabilities

| Role | Responsibilities |
|---|---|
| **Finance Officer** | Process invoices, review flagged transactions, reconcile bank statements, draft dispute emails, generate tax annexures and payment vouchers, view reports and forecasts. |
| **Auditor** | Read-only oversight: audit trail with hash-chain verification, decision review, reports and forecasts, tax annexures. |
| **Administrator** | Approve or reject registrations, manage users and roles, configure policies and thresholds, monitor system health, view the audit trail. |

Administrator accounts are created only by an existing administrator, and the system refuses to block, demote or remove the last active administrator.

### Use cases

- Log in
- Process invoice, including OCR data extraction, tax compliance check and risk and anomaly detection, extended by flagged-transaction review and payment voucher generation
- Reconcile bank statement, extended by dispute email drafting
- Generate tax annexure, extended by deadline alerts
- View reports and forecast
- View audit trail
- Manage system settings

## System architecture

```
┌──────────────────────────┐          ┌────────────────────────────────┐
│  React + TypeScript      │   JWT    │  FastAPI backend               │
│  Role-based dashboards   │◄────────►│  Authentication · Administration│
└──────────────────────────┘  HTTPS   │  Audit log · Reconciliation    │
                                      └───────┬─────────────────┬──────┘
                                              │                 │
                                   ┌──────────▼─────┐   ┌───────▼─────────┐
                                   │  PostgreSQL    │   │  Ollama         │
                                   │  (SQLite, dev) │   │  local LLM      │
                                   └────────────────┘   └─────────────────┘
```

An orchestrator coordinates four specialised agents and combines their outputs using fixed priority rules into one of four outcomes: approved, blocked, flagged for review, or uncertain.

| Agent | Responsibility |
|---|---|
| Transaction Processing | OCR and structuring, three-way match, bank reconciliation, payment vouchers |
| Compliance and Tax | Transaction classification, clause retrieval, compliance verdict with citation |
| Risk and Anomaly | Duplicate, blacklist, outlier and behavioural checks with explanations |
| Analytics and Reporting | Financial statements, management summaries, cash-flow forecasting |

## Technology stack

| Layer | Technologies |
|---|---|
| Frontend | React 19, TypeScript, Vite, Tailwind CSS 4, React Router, Lucide icons, Motion |
| Backend | Python, FastAPI, SQLAlchemy, Pydantic |
| Security | bcrypt password hashing, signed JWT access tokens, role-based access control |
| Data | PostgreSQL (SQLite for local development) |
| AI and documents | Ollama (local language models), Tesseract OCR, poppler |

## Repository structure

```
.
├── src/
│   ├── main.tsx · App.tsx · routes.tsx       Application entry and routing
│   ├── pages/
│   │   ├── Home.tsx                          Landing page
│   │   ├── LoginPage.tsx                     Sign in
│   │   ├── RegistrationPage.tsx              Access request
│   │   ├── admin/                            Administrator console
│   │   │   ├── AdminShell.tsx                Navigation and top bar
│   │   │   ├── AdminOverviewPage.tsx
│   │   │   ├── UserManagementPage.tsx
│   │   │   ├── PendingRegistrations.tsx
│   │   │   ├── PoliciesAIPage.tsx
│   │   │   ├── IntegrationsSecurityPage.tsx
│   │   │   └── MonitoringAuditPage.tsx
│   │   └── finance/                          Finance Officer workspace
│   ├── auditor-shell.tsx · auditor-pages.tsx Auditor portal
│   └── utils/reconciliationParser.ts         Statement parsing helpers
├── backend/                                  FastAPI service (run from this folder)
│   ├── main.py                               Routes: auth, admin, invoices, reconciliation, reports, audit
│   ├── agents.py                             Extraction, tax check, risk check, orchestrator, forecast
│   ├── models.py · database.py · security.py · audit.py
│   └── requirements.txt
├── reconciliation_parser.py                  Rule-based reconciliation engine
├── public/                                   Static assets
└── README.md
```

## Getting started

### Prerequisites

- Node.js 20 or later
- Python 3.10 or later
- `tesseract-ocr` and `poppler-utils` (only for scanned bank statements)

### Frontend

```bash
npm install
npm run dev
```

The development server runs at `http://localhost:3000`.

### Backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate                 # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# create the first accounts (see "First sign-in" below), then start the API
uvicorn main:app --reload                 # serves the API at http://localhost:8000
```

Interactive API documentation is available at `http://localhost:8000/docs`.

> **Cross-origin access.** The API allows requests from `http://localhost:3000` and `http://localhost:5173`. For a deployed frontend, add its address to `allow_origins` in `backend/main.py`, or the browser will block every request.

### First sign-in

New people register from the website and wait for approval, so the very first administrator has to be seeded. On the first start, if the database has no users and `SEED_PASSWORD` is set, the API creates one administrator, one finance officer and one auditor:

```bash
export SEED_PASSWORD='choose-a-strong-password'
export ADMIN_EMAIL=you@example.com
export OFFICER_EMAIL=officer@example.com
export AUDITOR_EMAIL=auditor@example.com
uvicorn main:app --reload
```

Use `python set_users.py` later to change those accounts' emails and password. Do not commit real credentials.

## Configuration

### Backend

| Variable | Description | Default |
|---|---|---|
| `DATABASE_URL` | SQLAlchemy connection string | `sqlite:///./finagent.db` |
| `JWT_SECRET` | Key used to sign access tokens. Always set a long random value. | `dev-secret-change-me` |
| `SEED_PASSWORD` | Password for the three seeded accounts on first start (nothing is seeded if unset) | none |
| `ADMIN_EMAIL` · `OFFICER_EMAIL` · `AUDITOR_EMAIL` | Emails of the seeded accounts | see `backend/main.py` |
| `OLLAMA_URL` · `OLLAMA_MODEL` | Local language model used for extraction and explanations | `http://localhost:11434` · `qwen2.5:1.5b` |

```bash
export DATABASE_URL="postgresql+psycopg2://finagent:password@localhost:5432/finagent"
export JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
```

### Frontend

Create `.env.local` (ignored by git):

```bash
VITE_API_URL=http://localhost:8000
```

## Authentication and approval workflow

1. A person requests access from the registration page and selects **Finance Officer** or **Auditor**. Administrator accounts cannot be requested publicly.
2. Names and emails are validated on the page and again on the server (plain letters and ASCII emails only, no emojis). The server stores the request with status `pending`. A client can never set its own status.
3. An administrator reviews the request under **Pending Registrations**, and may correct the requested role before approving.
4. Approval sets the status to `active` and the user can sign in. Pending, rejected and blocked accounts receive a clear message and no token.
5. Every API request re-reads the account from the database, so blocking or changing a role takes effect immediately.

Account states: `pending` · `active` · `rejected` · `blocked`

Guarantees enforced by the API:

- Approval can never promote a user to administrator.
- Only an existing administrator can create administrator accounts.
- The last active administrator cannot be blocked, demoted or removed.
- Registration, approval, rejection and login are written to the hash-chained audit log.

## Security

- Passwords are hashed with bcrypt. Access tokens are signed JWTs that expire after 60 minutes.
- Authorisation is enforced on the server using the role stored in the database. Interface-level hiding is a convenience, not a control.
- Request schemas reject unknown fields, preventing clients from supplying privileged attributes.
- Audit records are hash-chained and append-only. Verification recomputes the chain and reports the first broken entry.
- Secrets are supplied through environment variables, and `.env*` files are excluded from version control.
- Before any non-local deployment: replace the default credentials, set a strong `JWT_SECRET`, serve over HTTPS, and add rate limiting to the login and registration endpoints.

## Implementation status

Measured against the 70 functional requirements in the SRS: roughly 62% covered (done requirements count in full, simplified ones count half).

| Area | Status |
|---|---|
| Database, JWT login, role checks, hash-chained audit log with verification | Done |
| Registration with admin approval (registration page, approval screen, endpoints) | Done. Approval and rejection emails are not sent yet |
| Orchestrator and arbitration rules, three-way match, vouchers with batch hash, dispute emails | Done |
| Risk detection | Rule-based (duplicates, blacklist, outliers, new vendors, weekends, round numbers) |
| Tax compliance | Simplified: a small built-in rate table with clause citation, no clause retrieval |
| Reports and forecast | P&L, simplified balance sheet, moving-average and linear-trend forecast |
| Bank reconciliation | Rule-based, CSV statements only |
| Finance Officer screens: invoices, review queue, reconciliation, reports | Connected to the API |
| Administrator screens other than Pending Registrations | Interface only, sample data |
| Auditor portal | Interface only, sample data (the audit endpoints exist) |
| Password recovery, complaints | Pages exist, backend endpoints not yet built |
| FinBot, deadlines and notifications, tax annexures, knowledge base management, onboarding wizard | Not started |

## Roadmap

- [x] Registration with administrator approval
- [ ] Approval and rejection emails (FastAPI-Mail)
- [ ] Password recovery by emailed reset link
- [ ] Connect User Management and the administrator overview to live data
- [ ] Connect the auditor portal to the audit trail and verification endpoints
- [ ] Tax knowledge base with clause retrieval, annexure export and administrator updates
- [ ] Deadline calendar, reminders and notification feed
- [ ] FinBot conversational query module
- [ ] PDF and scanned bank statements, vendor template library
- [ ] Containerised deployment with Docker Compose

## Project information

| | |
|---|---|
| **Project** | FinAgent, Final Year Project |
| **Team** | Ayesha Rauf ,Aqsa Ishaq , Musfira Umer |
| **Supervisor** | Miss Aqsa Younas|
| **Institution** | Fast-Nuces |
