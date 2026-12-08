import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { api, money } from "./utils/api"; // file is at src/auditor-pages.tsx, so utils is src/utils/api
import {
  Icon,
  Button,
  Badge,
  Section,
  PanelHeader,
  PageHeader,
  FeedbackBanner,
  EmptyState,
  type IconName,
} from "./ui";

/* ------------------------------------------------------------------ helpers */

const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong");

/** Backend timestamps are naive UTC (no "Z"). Treat them as UTC and show them in local time. */
function parseTime(v: unknown): Date | null {
  if (!v) return null;
  let s = String(v);
  if (s.includes("T") && !/[zZ]$|[+-]\d{2}:?\d{2}$/.test(s)) s += "Z";
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

const fmtDateTime = (d: Date | null) =>
  d
    ? d.toLocaleString("en-GB", {
        day: "2-digit", month: "short", year: "numeric",
        hour: "2-digit", minute: "2-digit", second: "2-digit",
      })
    : "-";

/** Plain dates such as invoice_date ("2026-12-08") have no time zone. */
const fmtDate = (s?: string | null) => {
  if (!s) return "-";
  const d = new Date(`${String(s).slice(0, 10)}T00:00:00`);
  return Number.isNaN(d.getTime())
    ? String(s)
    : d.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" });
};

const shortHash = (h: string) => (h && h.length > 14 ? `${h.slice(0, 6)}…${h.slice(-4)}` : h || "-");
const humanize = (s: string) => {
  const t = (s || "").replace(/_/g, " ").trim();
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : "-";
};

function downloadCsv(filename: string, rows: (string | number | null | undefined)[][]) {
  const esc = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const blob = new Blob([rows.map((r) => r.map(esc).join(",")).join("\n")], {
    type: "text/csv;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** GET helper with loading and error state. */
function useApi<T>(path: string) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await api(path));
    } catch (e) {
      setError(msg(e));
    }
    setLoading(false);
  }, [path]);
  useEffect(() => {
    load();
  }, [load]);
  return { data, loading, error, reload: load };
}

function StatCard({
  label,
  value,
  detail,
  icon,
  tone = "info",
}: {
  label: string;
  value: string;
  detail: string;
  icon: IconName;
  tone?: string;
}) {
  return (
    <div className="stat-card">
      <span className={"stat-icon stat-" + tone}>
        <Icon name={icon} />
      </span>
      <span>
        <small>{label}</small>
        <strong>{value}</strong>
        <em>{detail}</em>
      </span>
    </div>
  );
}

/* --------------------------------------------------------------- audit data */

export interface AuditEntry {
  id: string;          // "AUD-12"
  rawId: number;
  time: string;        // formatted, local time
  ts: number;          // epoch ms
  actor: string;
  action: string;      // readable label
  rawAction: string;   // e.g. "process_invoice"
  entity: string;      // "Invoice #12"
  entityKind: string;  // "invoice"
  entityId: number | null;
  type: string;        // Decision | Review | Configuration | Access | Transaction
  tone: "ok" | "warning" | "danger";
  hash: string;
  previous: string;
  source: string;
  explanation: string;
  details: string;
  rule: string;        // arbitration rule, only for process_invoice
  outcome: string;     // approved | blocked | human_review | closed | stuck, only for process_invoice
}

const CONFIG_ACTIONS = [
  "update_settings", "create_vendor", "update_vendor", "save_vendor_template", "create_user", "update_user",
];
const ACCESS_ACTIONS = ["login", "register", "password_reset_requested", "password_reset_completed"];

function auditType(a: string) {
  if (a === "process_invoice") return "Decision";
  if (a.startsWith("review_")) return "Review";
  if (CONFIG_ACTIONS.includes(a) || a.startsWith("registration_")) return "Configuration";
  if (ACCESS_ACTIONS.includes(a)) return "Access";
  return "Transaction";
}

/** Turns one /audit row (AuditLog model) into what the pages show. */
function toAuditEntry(r: any): AuditEntry {
  const rawAction = String(r.action ?? "");
  const details = String(r.details ?? "");
  const kind = String(r.entity_type ?? "");
  const entityId: string | null = r.entity_id == null || r.entity_id === "" ? null : String(r.entity_id);
  const when = parseTime(r.timestamp);

  let action = humanize(rawAction);
  let tone: AuditEntry["tone"] = "ok";
  let rule = "";
  let outcome = "";
  let explanation = details || "No further details were recorded for this entry.";
  let source = kind ? humanize(kind) : "Audit log";

  if (rawAction === "process_invoice") {
    const m = /rule=([A-Za-z0-9_]+);\s*action=([a-z_]+);?\s*([\s\S]*)$/.exec(details);
    if (m) {
      rule = m[1];
      outcome = m[2];
      explanation = m[3].trim() || explanation;
      source = `Arbitration rule ${rule}`;
    }
    if (outcome === "approved") action = rule === "R5_auto_approve" ? "Transaction auto-approved" : "Transaction approved";
    else if (outcome === "blocked") { action = "Transaction blocked"; tone = "danger"; }
    else if (outcome === "human_review") { action = "Transaction flagged for review"; tone = "warning"; }
    else if (outcome === "closed") action = "Invoice closed (nothing payable)";
    else if (outcome === "stuck") { action = "Transaction stuck (agent failed)"; tone = "warning"; }
    else action = "Invoice processed";
  } else if (rawAction === "review_approve") {
    action = "Human review: approved";
  } else if (rawAction === "review_reject") {
    action = "Human review: rejected";
    tone = "warning";
  }

  const rawId = Number(r.id);
  return {
    id: `AUD-${rawId}`,
    rawId,
    time: fmtDateTime(when),
    ts: when ? when.getTime() : 0,
    actor: r.user_name ?? (r.user_id ? `User #${r.user_id}` : "FinAgent (system)"),
    action,
    rawAction,
    entity: kind ? `${humanize(kind)}${entityId != null ? ` #${entityId}` : ""}` : "-",
    entityKind: kind.toLowerCase(),
    entityId: entityId != null && Number.isFinite(Number(entityId)) ? Number(entityId) : null,
    type: auditType(rawAction),
    tone,
    hash: String(r.current_hash ?? ""),
    previous: String(r.previous_hash ?? ""),
    source,
    explanation,
    details,
    rule,
    outcome,
  };
}

/** Audit log, newest first. */
function useAudit(limit = 2000) {
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const rows = (await api(`/audit?limit=${limit}`)) as any[];
      setEntries(rows.map(toAuditEntry));
    } catch (e) {
      setError(msg(e));
    }
    setLoading(false);
  }, [limit]);
  useEffect(() => {
    load();
  }, [load]);
  return { entries, loading, error, reload: load };
}

/** GET /audit/verify returns { valid: boolean, first_broken_entry: number | null }. */
interface VerifyResult {
  ok: boolean;
  checked: number | null;
  brokenAt: number | null;
  at: Date;
}

function normVerify(r: any): Omit<VerifyResult, "at"> {
  const broken = r?.first_broken_entry;
  return {
    ok: r?.valid === true,
    checked: null,   // the endpoint does not report a count; the page shows the number of loaded entries instead
    brokenAt: broken == null ? null : Number(broken),
  };
}

function useVerify(auto: boolean) {
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(async () => {
    setRunning(true);
    setError(null);
    try {
      setResult({ ...normVerify(await api("/audit/verify")), at: new Date() });
    } catch (e) {
      setError(msg(e));
    }
    setRunning(false);
  }, []);
  useEffect(() => {
    if (auto) run();
  }, [auto, run]);
  return { result, running, error, run };
}

const RULE_LABEL: Record<string, string> = {
  R0_nothing_payable: "Nothing payable",
  R1_hard_flag: "Hard controls",
  R2_non_compliant: "Non-compliant tax",
  R3_soft_flag: "Soft risk flag",
  R4_tax_uncertain: "Tax uncertain",
  R4a_match_discrepancy: "Match discrepancy",
  R4b_high_value_gate: "High-value gate",
  R5_auto_approve: "Auto-approve",
  R6_timeout: "Agent timeout",
};

/* ---------------------------------------------------------------- dashboard */

export function AuditorDashboard() {
  const navigate = useNavigate();
  const { entries, loading, error } = useAudit(2000);
  const verify = useVerify(true);

  const stats = useMemo(() => {
    const now = new Date();
    const startOfDay = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const monthAgo = Date.now() - 30 * 24 * 3600 * 1000;
    const today = entries.filter((e) => e.ts >= startOfDay);
    const decisions = today.filter((e) => e.rawAction === "process_invoice");
    const auto = decisions.filter((e) => e.rule === "R5_auto_approve").length;

    const counts: Record<string, number> = {};
    entries
      .filter((e) => e.rawAction === "process_invoice" && e.rule && e.ts >= monthAgo)
      .forEach((e) => { counts[e.rule] = (counts[e.rule] ?? 0) + 1; });
    const ruleTotal = Object.values(counts).reduce((a, b) => a + b, 0);

    return {
      entriesToday: today.length,
      decisions: decisions.length,
      auto,
      autoPct: decisions.length ? ((auto / decisions.length) * 100).toFixed(1) : "0",
      flagged: decisions.filter((e) => e.outcome === "human_review").length,
      blocked: decisions.filter((e) => e.outcome === "blocked").length,
      reviewed: today.filter((e) => e.rawAction.startsWith("review_")).length,
      rules: Object.keys(counts).sort().map((rule) => ({
        rule,
        count: counts[rule],
        pct: Math.round((counts[rule] / ruleTotal) * 100),
      })),
    };
  }, [entries]);

  const v = verify.result;
  const broken = v ? !v.ok : false;

  return (
    <div className="page">
      <PageHeader title="Auditor Dashboard" />

      {error && <FeedbackBanner tone="error">{error}</FeedbackBanner>}
      {verify.error && <FeedbackBanner tone="error">Verification could not run: {verify.error}</FeedbackBanner>}

      <Section className="chain-health">
        <div className="chain-status">
          <span>
            <Icon name="shield" />
          </span>
          <div>
            {verify.running || !v ? (
              <Badge tone="info"><i />Checking</Badge>
            ) : broken ? (
              <Badge tone="danger"><i />Break detected</Badge>
            ) : (
              <Badge tone="success"><i />Verified</Badge>
            )}
            <h2>
              {verify.running || !v
                ? "Checking audit log integrity…"
                : broken
                  ? "Audit log integrity failure"
                  : "Audit log integrity confirmed"}
            </h2>
            <p>{v ? `Last verification ${fmtDateTime(v.at)}` : "Not verified yet"}</p>
          </div>
        </div>

        <Button disabled={verify.running} icon="refresh" kind="primary" onClick={verify.run}>
          {verify.running ? "Verifying…" : "Verify now"}
        </Button>
      </Section>

      <div className="monitor-stats auditor-stats">
        <StatCard detail="Since 00:00" icon="monitor" label="Entries Logged Today" value={String(stats.entriesToday)} />
        <StatCard
          detail={`${stats.autoPct}% of ${stats.decisions} decisions today`}
          icon="check"
          label="Auto-approved"
          tone="success"
          value={String(stats.auto)}
        />
        <StatCard detail="Sent to review today" icon="warning" label="Flagged" tone="warning" value={String(stats.flagged)} />
        <StatCard detail="Blocked today" icon="lock" label="Blocked" tone="danger" value={String(stats.blocked)} />
        <StatCard detail="Finance Officer decisions today" icon="users" label="Human-reviewed" value={String(stats.reviewed)} />
      </div>

      <div className="auditor-dashboard-grid">
        <Section>
          <PanelHeader
            action={
              <Button kind="quiet" onClick={() => navigate("/auditor/audit-trail")}>
                View audit trail
              </Button>
            }
            title="Recent activity"
          />
          {loading ? (
            <p style={{ padding: "0 30px" }}>Loading…</p>
          ) : entries.length === 0 ? (
            <EmptyState text="Activity will appear here as users and agents work." title="No audit entries yet" />
          ) : (
            entries.slice(0, 4).map((entry) => (
              <button
                key={entry.id}
                className="audit-activity"
                onClick={() => navigate("/auditor/audit-trail")}
                type="button"
              >
                <span className={entry.tone === "danger" ? "danger" : entry.tone === "warning" ? "warning" : ""}>
                  <Icon
                    name={entry.tone === "danger" ? "lock" : entry.tone === "warning" ? "user" : "check"}
                    size={15}
                  />
                </span>
                <div>
                  <strong>{entry.action}</strong>
                  <p>
                    {entry.entity} · {entry.actor}
                  </p>
                </div>
                <small>{entry.time.split(", ")[1] ?? entry.time}</small>
                <Icon name="arrow" size={14} />
              </button>
            ))
          )}
        </Section>

        <Section>
          <PanelHeader action={<Badge tone="info">Last 30 days</Badge>} title="Summary of Rules Applied" />
          {stats.rules.length === 0 ? (
            <EmptyState text="Rules appear here once invoices have been processed." title="No decisions in this period" />
          ) : (
            <div className="arbitration-chart">
              {stats.rules.map((r) => (
                <div key={r.rule}>
                  <span>{r.rule.split("_")[0]}</span>
                  <i>
                    <b style={{ width: `${r.pct}%` }} />
                  </i>
                  <strong>{r.count} · {r.pct}%</strong>
                  <small>{RULE_LABEL[r.rule] ?? r.rule}</small>
                </div>
              ))}
            </div>
          )}
        </Section>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------- audit trail */

export function AuditTrail() {
  const { entries, loading, error, reload } = useAudit(2000);
  const verify = useVerify(false);

  const [search, setSearch] = useState("");
  const [range, setRange] = useState("All time");
  const [actionType, setActionType] = useState("All action types");
  const [userFilter, setUserFilter] = useState("All users");
  const [entityType, setEntityType] = useState("All entity types");
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const users = useMemo(() => Array.from(new Set(entries.map((e) => e.actor))).sort(), [entries]);
  const types = useMemo(() => Array.from(new Set(entries.map((e) => e.type))).sort(), [entries]);
  const kinds = useMemo(
    () => Array.from(new Set(entries.map((e) => e.entityKind).filter(Boolean))).sort(),
    [entries],
  );

  const filtered = useMemo(() => {
    const days = range === "Today" ? 0 : range === "Last 7 days" ? 7 : range === "Last 30 days" ? 30 : null;
    const now = new Date();
    const cutoff =
      days === null
        ? 0
        : days === 0
          ? new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
          : Date.now() - days * 24 * 3600 * 1000;
    const q = search.trim().toLowerCase();
    return entries.filter(
      (e) =>
        e.ts >= cutoff &&
        (actionType === "All action types" || e.type === actionType) &&
        (userFilter === "All users" || e.actor === userFilter) &&
        (entityType === "All entity types" || e.entityKind === entityType) &&
        (!q || `${e.entity} ${e.action} ${e.actor} ${e.details} ${e.id}`.toLowerCase().includes(q)),
    );
  }, [entries, range, actionType, userFilter, entityType, search]);

  const selected = entries.find((e) => e.rawId === selectedId) ?? filtered[0] ?? entries[0];
  const v = verify.result;
  const failed = v ? !v.ok : false;
  const chain = entries.slice(0, 4);

  const exportCsv = () =>
    downloadCsv("audit-log.csv", [
      ["Entry", "Timestamp", "Actor", "Action", "Entity", "Details", "Previous hash", "Hash"],
      ...filtered.map((e) => [e.id, e.time, e.actor, e.action, e.entity, e.details, e.previous, e.hash]),
    ]);

  return (
    <div className="page">
      <PageHeader
        title="Audit Trail"
        actions={
          <>
            <Button icon="download" onClick={() => window.print()}>
              Print / PDF
            </Button>
            <Button icon="download" kind="primary" onClick={exportCsv} disabled={filtered.length === 0}>
              Export CSV
            </Button>
          </>
        }
      />

      {error && <FeedbackBanner tone="error">{error}</FeedbackBanner>}
      {verify.error && <FeedbackBanner tone="error">Verification could not run: {verify.error}</FeedbackBanner>}

      <div className="audit-integrity-layout">
        <Section>
          <PanelHeader
            action={
              <div className="integrity-actions">
                <Button disabled={verify.running} icon="shield" kind="primary" onClick={verify.run}>
                  {verify.running ? "Verifying…" : "Run verification"}
                </Button>
              </div>
            }
            eyebrow="Hash-chain assurance"
            title="Integrity check"
          />
          <div className="integrity-body">
            <div className={`integrity-score ${failed ? "failed" : ""}`}>
              <span>
                <Icon name={failed ? "warning" : "check"} />
              </span>
              <div>
                <strong>
                  {verify.running
                    ? `Checking ${entries.length.toLocaleString()} entries`
                    : !v
                      ? "Not verified yet"
                      : failed
                        ? "Chain integrity failure"
                        : "Chain verified"}
                </strong>
                <p>
                  {verify.running
                    ? "Recomputing linked hashes…"
                    : !v
                      ? "Press Run verification to check every link in the chain."
                      : failed
                        ? v.brokenAt != null
                          ? `The first invalid link was found at AUD-${v.brokenAt}.`
                          : "A broken link was found in the chain."
                        : `No missing or modified records detected${v.checked != null ? ` (${v.checked} checked)` : ""}.`}
                </p>
              </div>
            </div>
            {verify.running && (
              <div className="verify-progress">
                <i />
              </div>
            )}
            {v && !failed && !verify.running && (
              <FeedbackBanner>Verification passed at {fmtDateTime(v.at)}. Every previous hash matches the next entry.</FeedbackBanner>
            )}
            {v && failed && !verify.running && (
              <FeedbackBanner tone="error">
                Tampering alert{v.brokenAt != null ? `: AUD-${v.brokenAt} does not match its recorded previous hash` : ""}.
                Preserve evidence and escalate immediately.
              </FeedbackBanner>
            )}
          </div>
        </Section>

        <Section>
          <PanelHeader
            action={
              <Badge tone={!v ? "neutral" : failed ? "danger" : "success"}>
                {!v ? "Not checked" : failed ? "Break detected" : "Verified"}
              </Badge>
            }
            eyebrow="Latest linked records"
            title="Chain visualization"
          />
          {chain.length === 0 ? (
            <EmptyState text="Entries will be linked here as they are logged." title="No audit entries yet" />
          ) : (
            <div className={`chain-blocks ${failed ? "has-break" : ""}`}>
              {chain.map((entry) => {
                const isBroken = failed && v?.brokenAt != null && entry.rawId >= v.brokenAt;
                return (
                  <div key={entry.id} className={isBroken ? "broken" : ""}>
                    <span>
                      <Icon name={isBroken ? "warning" : "check"} size={14} />
                    </span>
                    <strong>{entry.id}</strong>
                    <small title={entry.hash}>{shortHash(entry.hash)}</small>
                  </div>
                );
              })}
            </div>
          )}
        </Section>
      </div>

      <Section>
        <PanelHeader
          action={<Button kind="quiet" onClick={reload}>Refresh</Button>}
          title="Audit event log"
        />
        <div className="filter-bar audit-filters">
          <label className="search-field">
            <Icon name="search" size={15} />
            <input
              aria-label="Search audit trail"
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search entity, action, user or details"
              value={search}
            />
          </label>
          <select aria-label="Date range" onChange={(e) => setRange(e.target.value)} value={range}>
            <option>All time</option>
            <option>Today</option>
            <option>Last 7 days</option>
            <option>Last 30 days</option>
          </select>
          <select aria-label="User" onChange={(e) => setUserFilter(e.target.value)} value={userFilter}>
            <option>All users</option>
            {users.map((u) => <option key={u}>{u}</option>)}
          </select>
          <select aria-label="Action type" onChange={(e) => setActionType(e.target.value)} value={actionType}>
            <option>All action types</option>
            {types.map((t) => <option key={t}>{t}</option>)}
          </select>
          <select aria-label="Entity type" onChange={(e) => setEntityType(e.target.value)} value={entityType}>
            <option>All entity types</option>
            {kinds.map((k) => <option key={k} value={k}>{humanize(k)}</option>)}
          </select>
        </div>

        {loading ? (
          <p style={{ padding: "0 30px" }}>Loading…</p>
        ) : filtered.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Timestamp</th>
                  <th>Actor</th>
                  <th>Action</th>
                  <th>Entity</th>
                  <th>Hash</th>
                  <th>Record</th>
                </tr>
              </thead>
              <tbody>
                {filtered.slice(0, 300).map((item) => (
                  <tr key={item.id} className={selected?.rawId === item.rawId ? "selected-row" : ""}>
                    <td data-label="Timestamp">{item.time}</td>
                    <td data-label="Actor"><strong>{item.actor}</strong></td>
                    <td data-label="Action">{item.action}</td>
                    <td data-label="Entity">{item.entity}</td>
                    <td data-label="Hash"><code title={item.hash}>{shortHash(item.hash)}</code></td>
                    <td data-label="Record">
                      <Button kind="quiet" onClick={() => setSelectedId(item.rawId)}>Inspect</Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {filtered.length > 300 && (
              <p style={{ fontSize: 12, padding: "8px 12px" }}>
                Showing the latest 300 of {filtered.length} matching entries. Narrow the filters or export CSV for all of them.
              </p>
            )}
          </div>
        ) : (
          <EmptyState
            text="Change the date, user, action type, entity type, or search text."
            title="No entries match your selected filters"
          />
        )}
      </Section>

      {selected && (
        <Section className="entry-detail">
          <PanelHeader action={<Badge tone="success">Hash linked</Badge>} eyebrow={selected.id} title="Entry detail" />
          <div className="entry-detail-grid">
            <div><span>Timestamp</span><strong>{selected.time}</strong></div>
            <div><span>Actor</span><strong>{selected.actor}</strong></div>
            <div><span>Action</span><strong>{selected.action}</strong></div>
            <div><span>Entity</span><strong>{selected.entity}</strong></div>
            <div><span>Previous hash</span><code style={{ wordBreak: "break-all" }}>{selected.previous || "-"}</code></div>
            <div><span>Current hash</span><code style={{ wordBreak: "break-all" }}>{selected.hash || "-"}</code></div>
          </div>
          <div className="evidence-detail">
            <div><span>Decision explanation</span><p>{selected.explanation}</p></div>
            <div><span>Sources</span><p>{selected.source}</p></div>
          </div>
        </Section>
      )}
    </div>
  );
}

/* ---------------------------------------------------------- decision review */

const DECIDED = ["approved", "paid", "blocked", "pending_review", "rejected", "closed", "stuck"];
const STATUS_LABEL: Record<string, string> = {
  approved: "Approved", paid: "Paid", blocked: "Blocked", pending_review: "Pending review",
  rejected: "Rejected", closed: "Closed", stuck: "Stuck",
};
const statusTone = (s: string) =>
  s === "approved" || s === "paid" ? "success" : s === "blocked" || s === "rejected" ? "danger" : "warning";
const confTone = (pct: number) => (pct >= 90 ? "success" : pct >= 70 ? "warning" : "danger");

export function DecisionReview() {
  const { data: invoices, loading, error } = useApi<any[]>("/invoices");
  const audit = useAudit(2000);
  const [statusFilter, setStatusFilter] = useState("all");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<any>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const decided = useMemo(
    () => (invoices ?? []).filter((i) => DECIDED.includes(i.processing_status)),
    [invoices],
  );
  const list = statusFilter === "all" ? decided : decided.filter((i) => i.processing_status === statusFilter);

  useEffect(() => {
    if (selectedId == null && list.length) setSelectedId(list[0].id);
  }, [list, selectedId]);

  useEffect(() => {
    if (selectedId == null) return;
    let cancelled = false;
    setDetailLoading(true);
    setDetailError(null);
    api(`/invoices/${selectedId}`)
      .then((d) => { if (!cancelled) setDetail(d); })
      .catch((e) => { if (!cancelled) setDetailError(msg(e)); })
      .finally(() => { if (!cancelled) setDetailLoading(false); });
    return () => { cancelled = true; };
  }, [selectedId]);

  const d = detail && detail.id === selectedId ? detail : null;
  const extractionPct = d ? Math.round((d.confidence_score ?? 0) * 100) : 0;
  const taxPct = d?.tax ? Math.round((d.tax.confidence_score ?? 0) * 100) : null;

  const reviewer = (() => {
    if (!d) return null;
    const act = audit.entries.find(
      (e) => e.entityKind === "invoice" && e.entityId === d.id && e.rawAction.startsWith("review_"),
    );
    if (d.processing_status === "pending_review")
      return { label: "Pending", note: "Waiting for a Finance Officer decision.", human: true, pending: true };
    if (act)
      return {
        label: `${act.actor} · ${act.rawAction === "review_approve" ? "Approved" : "Rejected"}`,
        note: act.details || "No reason was recorded.",
        human: true,
        pending: false,
      };
    if (d.processing_status === "blocked")
      return { label: "Not applicable", note: "Blocked automatically before any review.", human: false, pending: false };
    return { label: "Not required", note: d.decision?.reason ?? "", human: false, pending: false };
  })();

  return (
    <div className="page">
      <PageHeader title="Decision Review" />
      {error && <FeedbackBanner tone="error">{error}</FeedbackBanner>}

      <div className="review-layout">
        <Section className="transaction-list">
          <PanelHeader
            action={
              <select
                aria-label="Filter decision outcomes"
                onChange={(e) => { setStatusFilter(e.target.value); setSelectedId(null); }}
                value={statusFilter}
              >
                <option value="all">All outcomes</option>
                {DECIDED.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
              </select>
            }
            eyebrow="Recorded outcomes"
            title="Transactions"
          />
          {loading ? (
            <p style={{ padding: "0 30px" }}>Loading…</p>
          ) : list.length === 0 ? (
            <EmptyState text="Processed invoices will appear here." title="No decisions recorded" />
          ) : (
            list.map((inv) => (
              <button
                key={inv.id}
                className={selectedId === inv.id ? "active" : ""}
                onClick={() => setSelectedId(inv.id)}
                type="button"
              >
                <div>
                  <strong>{inv.invoice_number ?? `Invoice #${inv.id}`}</strong>
                  <Badge tone={statusTone(inv.processing_status)}>{STATUS_LABEL[inv.processing_status]}</Badge>
                </div>
                <p>{inv.vendor_name ?? "Unknown supplier"}</p>
                <span>
                  <strong>{inv.total_amount == null ? "-" : money(inv.total_amount)}</strong>
                  <small>{fmtDate(inv.invoice_date)}</small>
                </span>
              </button>
            ))
          )}
        </Section>

        <div className="decision-panels">
          {detailError && <FeedbackBanner tone="error">{detailError}</FeedbackBanner>}
          {!d ? (
            <Section>
              <p style={{ padding: "0 30px" }}>{detailLoading ? "Loading…" : "Select a transaction to see its evidence."}</p>
            </Section>
          ) : (
            <>
              <Section>
                <PanelHeader
                  action={<Badge tone={confTone(extractionPct)}>{extractionPct}% extraction confidence</Badge>}
                  eyebrow={`${d.invoice_number ?? `#${d.id}`} · ${humanize(d.category ?? "")}`}
                  title="Decision evidence"
                />
                <div className="invoice-summary">
                  <div><span>Vendor</span><strong>{d.vendor_name ?? "-"}</strong></div>
                  <div><span>Total amount</span><strong>{d.total_amount == null ? "-" : money(d.total_amount)}</strong></div>
                  <div><span>Invoice date</span><strong>{fmtDate(d.invoice_date)}</strong></div>
                  <div><span>Due date</span><strong>{fmtDate(d.due_date)}</strong></div>
                </div>
                <div className="confidence-fields">
                  <div>
                    <span>Extraction confidence</span>
                    <Badge tone={confTone(extractionPct)}>{extractionPct}%</Badge>
                  </div>
                  <div>
                    <span>Tax clause confidence</span>
                    {taxPct == null ? <Badge tone="neutral">n/a</Badge> : <Badge tone={confTone(taxPct)}>{taxPct}%</Badge>}
                  </div>
                  <div>
                    <span>Risk score</span>
                    {d.risk ? (
                      <Badge tone={d.risk.flag_type === "hard" ? "danger" : d.risk.flag_type === "soft" ? "warning" : "success"}>
                        {d.risk.risk_score}
                      </Badge>
                    ) : <Badge tone="neutral">n/a</Badge>}
                  </div>
                </div>
              </Section>

              <div className="decision-grid">
                <Section>
                  <PanelHeader eyebrow="Purchase order · receipt · invoice" title="Three-way match" />
                  {d.match ? (
                    <div className="decision-callout">
                      <span className={["matched", "not_required"].includes(d.match.match_status) ? "success" : "warning"}>
                        <Icon name={["matched", "not_required"].includes(d.match.match_status) ? "check" : "warning"} />
                      </span>
                      <div>
                        <strong>{humanize(d.match.match_status)}</strong>
                        <p>{d.match.details}</p>
                      </div>
                    </div>
                  ) : (
                    <p style={{ padding: "0 30px" }}>No match record was stored for this invoice.</p>
                  )}
                </Section>

                <Section>
                  <PanelHeader
                    action={d.tax?.kb_version ? <Badge tone="info">KB {d.tax.kb_version}</Badge> : undefined}
                    eyebrow="Tax determination"
                    title="Tax verdict"
                  />
                  {d.tax ? (
                    <div className="tax-verdict">
                      <strong>
                        {humanize(d.tax.decision_status)}
                        {d.tax.tax_rate != null ? ` · ${d.tax.tax_rate}%` : ""}
                      </strong>
                      <p>
                        <b>{d.tax.clause_id ? `Clause ${d.tax.clause_id}:` : "No clause cited:"}</b> {d.tax.explanation}
                      </p>
                      <small>Decided {fmtDateTime(parseTime(d.tax.decided_at))}</small>
                    </div>
                  ) : (
                    <p style={{ padding: "0 30px" }}>No tax decision was stored for this invoice.</p>
                  )}
                </Section>
              </div>

              <Section>
                <PanelHeader eyebrow="Control precedence" title="Risk and arbitration" />
                <div className="risk-arbitration">
                  <div>
                    {d.risk ? (
                      <>
                        <Badge tone={d.risk.flag_type === "hard" ? "danger" : d.risk.flag_type === "soft" ? "warning" : "success"}>
                          {d.risk.flag_type === "hard" ? "Hard flag" : d.risk.flag_type === "soft" ? "Soft flag" : "No flag"}
                        </Badge>
                        <strong>Risk score {d.risk.risk_score} · {d.risk.detection_method ?? "rule based"}</strong>
                        <p>{d.risk.explanation}</p>
                      </>
                    ) : (
                      <p>No risk assessment was stored for this invoice.</p>
                    )}
                  </div>
                  <div>
                    <span>Arbitration rule applied</span>
                    <strong>{d.decision ? `${d.decision.rule_applied} · ${d.decision.final_action}` : "No decision recorded"}</strong>
                    <p>{d.decision?.reason ?? ""}</p>
                  </div>
                </div>
              </Section>

              {reviewer && (
                <Section>
                  <PanelHeader
                    action={<Badge tone={reviewer.pending ? "warning" : "neutral"}>{reviewer.human ? "Human review" : "No review"}</Badge>}
                    title="Reviewer outcome"
                  />
                  <div className="reviewer-record">
                    <Icon name="user" />
                    <div>
                      <strong>{reviewer.label}</strong>
                      <p>{reviewer.note}</p>
                    </div>
                  </div>
                </Section>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

/* --------------------------------------------------------- reports/forecast */

interface StoredReport {
  id: number;
  period: string;
  generated_at: string;
  content: any;
}

export function ReportsForecast() {
  const { data, loading, error } = useApi<StoredReport[]>("/reports");
  const [reportType, setReportType] = useState("Profit & Loss");
  const [reportId, setReportId] = useState<number | null>(null);

  const reports = data ?? [];
  const rep = reports.find((r) => r.id === reportId) ?? reports[0];
  const c = rep?.content;
  const pnl = c?.pnl;
  const bs = c?.balance_sheet;
  const fc = c?.forecast;

  const statementRows: [string, string][] = !rep
    ? []
    : reportType === "Balance Sheet"
      ? [
          ["Cash", money(bs.assets.cash)],
          ["Accounts payable (issued, not yet reconciled)", money(bs.liabilities.accounts_payable)],
          ["Equity", money(bs.equity)],
        ]
      : reportType === "Management Summary"
        ? [
            ["Revenue", money(pnl.revenue)],
            ["Expenses", money(pnl.expenses)],
            ["Net profit", money(pnl.net_profit)],
          ]
        : [
            ["Revenue", money(pnl.revenue)],
            ...Object.entries((pnl.expenses_by_category ?? {}) as Record<string, number>).map(
              ([k, v]) => [`Expenses · ${k}`, money(v)] as [string, string],
            ),
            ["Total expenses", money(pnl.expenses)],
            ["Net profit", money(pnl.net_profit)],
          ];

  const values: number[] = fc?.values ?? [];
  const maxAbs = Math.max(1, ...values.map((v) => Math.abs(v)));
  const limited = !fc || fc.method === "none" || fc.method === "moving_average";

  return (
    <div className="page">
      <PageHeader title="Reports & Forecast" />
      {error && <FeedbackBanner tone="error">{error}</FeedbackBanner>}

      {loading ? (
        <Section><p style={{ padding: "0 30px" }}>Loading…</p></Section>
      ) : !rep ? (
        <Section>
          <EmptyState
            text="A Finance Officer needs to generate a report from the Reports page first. Stored reports appear here."
            title="No stored report yet"
          />
        </Section>
      ) : (
        <>
          <Section>
            <div className="report-controls">
              <label className="field">
                <span>Report type</span>
                <select onChange={(e) => setReportType(e.target.value)} value={reportType}>
                  <option>Profit & Loss</option>
                  <option>Balance Sheet</option>
                  <option>Management Summary</option>
                </select>
              </label>
              <label className="field">
                <span>Stored report</span>
                <select onChange={(e) => setReportId(Number(e.target.value))} value={rep.id}>
                  {reports.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.period} · {fmtDateTime(parseTime(r.generated_at))}
                    </option>
                  ))}
                </select>
              </label>
              <Button
                icon="download"
                onClick={() =>
                  downloadCsv(`${reportType.replace(/\W+/g, "-").toLowerCase()}-report-${rep.id}.csv`, [
                    ["Line item", "Amount"],
                    ...statementRows,
                  ])
                }
              >
                Download CSV
              </Button>
            </div>
          </Section>

          <div className="reports-layout">
            <Section>
              <PanelHeader
                action={<Badge tone="success">Stored {fmtDateTime(parseTime(rep.generated_at))}</Badge>}
                eyebrow={rep.period}
                title={reportType}
              />
              <div className="statement">
                {statementRows.map(([label, val], idx) => (
                  <div key={label} className={idx === statementRows.length - 1 ? "total" : ""}>
                    <span>{label}</span>
                    <strong>{val}</strong>
                  </div>
                ))}
              </div>
              {reportType === "Balance Sheet" && bs?.note && (
                <p style={{ fontSize: 11.5, padding: "8px 30px" }}>{bs.note}</p>
              )}
            </Section>

            <Section>
              <PanelHeader title="Executive summary" />
              <div className="management-summary">
                <p>{c?.summary}</p>
                {c?.kb_note && <p>{c.kb_note}</p>}
                <div>
                  <Icon name="eye" />
                  <span>
                    <strong>Auditor note</strong>
                    <small>This is a stored management summary, not an independent assurance opinion.</small>
                  </span>
                </div>
              </div>
            </Section>
          </div>

          <Section>
            <PanelHeader
              action={<Badge tone="neutral">{fc?.method ? humanize(fc.method) : "No forecast"}</Badge>}
              eyebrow="Next three months"
              title="Cash-flow forecast"
            />
            <FeedbackBanner tone={limited ? "warning" : undefined}>{fc?.note ?? "No forecast available."}</FeedbackBanner>
            {values.length > 0 && (
              <div className="forecast-chart">
                {values.map((v, i) => (
                  <div key={i}>
                    <strong>{money(v)}</strong>
                    <i style={{ height: `${Math.max(6, Math.round((Math.abs(v) / maxAbs) * 100))}%` }} />
                    <span>Month +{i + 1}</span>
                  </div>
                ))}
              </div>
            )}
          </Section>
        </>
      )}
    </div>
  );
}

/* ---------------------------------------------------------- tax annexures */

interface AnnexureRow {
  invoice_id: number;
  invoice_number: string | null;
  vendor_name: string | null;
  invoice_date: string | null;
  category: string;
  total_amount: number | null;
  tax_amount: number | null;
  clause_id: string | null;
  rate: number | null;
  confidence: number;
  status: string;
  explanation: string;
  kb_version: string;
  reason?: string;
}

interface AnnexureResponse {
  kb_version: string;
  threshold: number;
  included: AnnexureRow[];
  manual: AnnexureRow[];
}

export function TaxAnnexures() {
  const { data, loading, error } = useApi<AnnexureResponse>("/tax/annexure");
  const [category, setCategory] = useState("all");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [openId, setOpenId] = useState<number | null>(null);

  const keep = (r: AnnexureRow) =>
    (category === "all" || r.category === category) &&
    (!from || (!!r.invoice_date && r.invoice_date >= from)) &&
    (!to || (!!r.invoice_date && r.invoice_date <= to));

  const included = (data?.included ?? []).filter(keep);
  const manual = (data?.manual ?? []).filter(keep);
  const threshold = Math.round((data?.threshold ?? 0.8) * 100);

  const exportAnnexure = () =>
    downloadCsv("tax-annexure.csv", [
      ["Invoice", "Supplier", "Invoice date", "Category", "Total", "Tax amount", "Clause", "Rate %", "Confidence %", "KB version"],
      ...included.map((r) => [
        r.invoice_number, r.vendor_name, r.invoice_date, r.category, r.total_amount, r.tax_amount,
        r.clause_id, r.rate, r.confidence, r.kb_version,
      ]),
    ]);

  return (
    <div className="page">
      <PageHeader
        title="Tax Annexures"
        actions={
          <Button icon="download" onClick={exportAnnexure} disabled={included.length === 0}>
            Export annexure
          </Button>
        }
      />
      {error && <FeedbackBanner tone="error">{error}</FeedbackBanner>}

      <Section>
        <div className="report-controls">
          <label className="field">
            <span>Category</span>
            <select onChange={(e) => setCategory(e.target.value)} value={category}>
              <option value="all">All categories</option>
              <option value="goods">Goods</option>
              <option value="services">Services</option>
              <option value="utility">Utility</option>
            </select>
          </label>
          <label className="field">
            <span>Invoice date from</span>
            <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
          </label>
          <label className="field">
            <span>Invoice date to</span>
            <input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
          </label>
          <div className="annexure-meta">
            <span>Knowledge base</span>
            <strong>{data?.kb_version ?? "-"}</strong>
          </div>
        </div>
      </Section>

      <Section>
        <PanelHeader
          action={<Badge tone="neutral">{included.length} record(s)</Badge>}
          eyebrow={`Compliant, with a cited clause, confidence ${threshold}% or higher`}
          title="Annexure table"
        />
        {loading ? (
          <p style={{ padding: "0 30px" }}>Loading…</p>
        ) : included.length === 0 ? (
          <EmptyState text="Nothing in the current filters meets the annexure rules." title="No annexure records" />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Invoice</th>
                  <th>Supplier</th>
                  <th>Tax amount</th>
                  <th>Cited clause</th>
                  <th>Confidence</th>
                  <th>Record</th>
                </tr>
              </thead>
              <tbody>
                {included.map((r) => (
                  <Fragment key={r.invoice_id}>
                    <tr>
                      <td data-label="Invoice"><strong>{r.invoice_number ?? `#${r.invoice_id}`}</strong></td>
                      <td data-label="Supplier">{r.vendor_name ?? "-"}</td>
                      <td data-label="Tax amount">{r.tax_amount == null ? "-" : money(r.tax_amount)}</td>
                      <td data-label="Cited clause">
                        <code>{r.clause_id}</code>{r.rate != null ? ` · ${r.rate}%` : ""}
                      </td>
                      <td data-label="Confidence">
                        <Badge tone={r.confidence >= 90 ? "success" : "warning"}>{r.confidence}%</Badge>
                      </td>
                      <td data-label="Record">
                        <Button kind="quiet" onClick={() => setOpenId(openId === r.invoice_id ? null : r.invoice_id)}>
                          {openId === r.invoice_id ? "Hide" : "View"}
                        </Button>
                      </td>
                    </tr>
                    {openId === r.invoice_id && (
                      <tr>
                        <td colSpan={6} style={{ fontSize: 12.5, lineHeight: 1.55 }}>
                          {r.explanation} <small>(knowledge base {r.kb_version})</small>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section>
        <PanelHeader
          action={
            <Badge tone={manual.length ? "warning" : "success"}>
              {manual.length ? `${manual.length} require attention` : "Nothing to verify"}
            </Badge>
          }
          eyebrow="Excluded from annexure"
          title="Manual verification list"
        />
        {manual.length === 0 ? (
          <p style={{ padding: "0 30px" }}>Every tax decision in the current filters qualifies for the annexure.</p>
        ) : (
          manual.map((r) => (
            <div className="manual-verification" key={r.invoice_id}>
              <span>
                <Icon name="warning" />
              </span>
              <div>
                <strong>{r.invoice_number ?? `#${r.invoice_id}`} · {r.vendor_name ?? "Unknown supplier"}</strong>
                <p>{r.reason ?? r.explanation}</p>
              </div>
              <Badge tone="warning">{r.confidence}% confidence</Badge>
            </div>
          ))
        )}
      </Section>
    </div>
  );
}

/* ------------------------------------------------------------------ FinBot */

export function FinBot() {
  const [messages, setMessages] = useState<{ from: "bot" | "user"; text: string; sources?: string }[]>([
    {
      from: "bot",
      text: "Ask about an invoice (by its number), an audit entry (for example AUD-12), blocked or flagged invoices, or tax decisions. I only answer from the records stored in the system.",
      sources: "Auditor permissions applied",
    },
  ]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);

  const handleSend = async (text?: string) => {
    const q = (text ?? input).trim();
    if (!q || sending) return;
    setMessages((prev) => [...prev, { from: "user", text: q }]);
    setInput("");
    setSending(true);
    try {
      const r = await api("/chat/query", { method: "POST", json: { question: q } });
      setMessages((prev) => [...prev, { from: "bot", text: r.answer, sources: r.sources }]);
    } catch (e) {
      setMessages((prev) => [
        ...prev,
        { from: "bot", text: `I could not get an answer: ${msg(e)}`, sources: "Request failed" },
      ]);
    }
    setSending(false);
  };

  return (
    <div className="page finbot-page">
      <PageHeader title="FinBot" />

      <Section className="chat-panel">
        <PanelHeader title="Ask FinBot" />
        <div className="chat-messages">
          {messages.map((m, index) => (
            <div key={index} className={`chat-message ${m.from}`}>
              {m.from === "bot" && (
                <span>
                  <Icon name="bot" />
                </span>
              )}
              <div>
                <small>{m.from === "bot" ? "FinBot" : "You"}</small>
                <p>{m.text}</p>
                {m.sources && (
                  <em>
                    <Icon name="report" size={13} />
                    {m.sources}
                  </em>
                )}
              </div>
            </div>
          ))}
          {sending && (
            <div className="chat-message bot">
              <span>
                <Icon name="bot" />
              </span>
              <div>
                <small>FinBot</small>
                <p>Looking through the records…</p>
              </div>
            </div>
          )}
        </div>

        <div className="suggested-prompts">
          {[
            "How many invoices are blocked?",
            "What needs review right now?",
            "Summarise tax decisions",
          ].map((promptText) => (
            <button key={promptText} onClick={() => handleSend(promptText)} disabled={sending} type="button">
              {promptText}
            </button>
          ))}
        </div>

        <form
          className="chat-composer"
          onSubmit={(e) => {
            e.preventDefault();
            handleSend();
          }}
        >
          <label>
            <Icon name="search" />
            <input
              aria-label="Ask FinBot"
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask about an invoice, tax decision, or audit entry…"
              value={input}
            />
          </label>
          <Button disabled={!input.trim() || sending} icon="arrow" kind="primary" type="submit">
            Send
          </Button>
        </form>
      </Section>
    </div>
  );
}
