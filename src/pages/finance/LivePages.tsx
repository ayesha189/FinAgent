// frontend/src/pages/finance/LivePages.tsx
import React, { useEffect, useRef, useState } from 'react';
import { api, downloadFile, money } from '../../utils/api';

type Tone = 'neutral' | 'success' | 'warning' | 'info';
const Badge = ({ children, tone = 'neutral' }: { children: React.ReactNode; tone?: Tone }) => (
    <span className={`badge badge-${tone}`}>{children}</span>
);
const Btn = ({
    children, kind = 'secondary', onClick, disabled,
}: {
    children: React.ReactNode; kind?: 'primary' | 'secondary' | 'quiet';
    onClick?: () => void; disabled?: boolean;
}) => (
    <button className={`action action-${kind}`} onClick={onClick} disabled={disabled} type="button">
        <span>{children}</span>
    </button>
);
const ErrorBox = ({ text }: { text: string | null }) =>
    text ? (
        <div role="alert" style={{
            margin: '0 0 14px', padding: '10px 14px', border: '1px solid #e5b4b4',
            background: '#fdf0f0', color: '#9b1c1c', borderRadius: 4, fontSize: 12.5
        }}>{text}</div>
    ) : null;
const msg = (e: unknown) => (e instanceof Error ? e.message : 'Something went wrong');
const toneOf = (s: string): Tone =>
    ['approved', 'paid', 'matched', 'not_required','compliant', 'none'].includes(s) ? 'success'
        : ['blocked', 'rejected', 'non_compliant', 'hard', 'mismatch', 'amount_mismatch',
            'missing_po', 'missing_grn', 'uncertain', 'soft'].includes(s) ? 'warning'
            : 'info';

// 1) Process invoice: upload, review fields, process, voucher
const FIELD_DEFS: [string, string, 'text' | 'date' | 'number'][] = [
    ['vendor_name', 'Supplier', 'text'],
    ['invoice_number', 'Invoice number', 'text'],
    ['invoice_date', 'Invoice date', 'date'],
    ['total_amount', 'Total amount', 'number'],
    ['tax_amount', 'Tax amount', 'number'],
    ['po_number', 'PO number', 'text'],
];

// spacing used inside the two Process invoice panels (same 30px inset as the other panels)
const PAD = '0 30px';
const CHECK_ROW: React.CSSProperties = { borderTop: '1px solid var(--line)', padding: '12px 0' };
const CHECK_TEXT: React.CSSProperties = { margin: '8px 0 0', fontSize: 12.5, lineHeight: 1.55 };
const SOURCE: React.CSSProperties = { color: 'var(--muted)' };

export function LiveInvoice() {
    const fileRef = useRef<HTMLInputElement>(null);
    const [busy, setBusy] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [up, setUp] = useState<any>(null);
    const [status, setStatus] = useState('');
    const [form, setForm] = useState<Record<string, string>>({});
    const [touched, setTouched] = useState<Record<string, boolean>>({});   // fields the officer edited
    const [category, setCategory] = useState('goods');
    const [dirty, setDirty] = useState(false);
    const [result, setResult] = useState<any>(null);

    const reset = () => { setUp(null); setResult(null); setError(null); setDirty(false); setTouched({}); };

    async function onFile(file: File) {
        reset();
        const ext = file.name.toLowerCase().match(/\.[^.]+$/)?.[0] ?? '';
        if (!['.pdf', '.png', '.jpg', '.jpeg', '.txt', '.eml'].includes(ext)) {
            setError('Only PDF, PNG, JPG, TXT or EML files are allowed.');
            return;
        }
        if (file.size > 10 * 1024 * 1024) {
            setError('File is too large. Maximum size is 10 MB.');
            return;
        }
        setBusy('Reading the document and extracting fields...');
        try {
            const fd = new FormData();
            fd.append('file', file);
            const r = await api('/invoices/upload', { method: 'POST', form: fd });
            setUp(r);
            setStatus(r.status);
            const f: Record<string, string> = {};
            FIELD_DEFS.forEach(([k]) => { f[k] = r.fields?.[k] == null ? '' : String(r.fields[k]); });
            setForm(f);
            setCategory(r.fields?.category ?? 'goods');
        } catch (e) { setError(msg(e)); }
        setBusy(null);
    }

    function buildPayload() {
        const p: Record<string, unknown> = { category };
        FIELD_DEFS.forEach(([k, , type]) => {
            const v = (form[k] ?? '').trim();
            if (v === '') return;
            p[k] = type === 'number' ? Number(v.replace(/,/g, '')) : v;
        });
        return p;
    }

    async function saveFields() {
        const r = await api(`/invoices/${up.invoice_id}/fields`, { method: 'PUT', json: buildPayload() });
        setStatus(r.status);
        setDirty(false);
        return r.status as string;
    }

    async function processNow() {
        setError(null);
        try {
            let st = status;
            if (dirty || st === 'manual_queue') {
                setBusy('Saving your corrections...');
                st = await saveFields();
            }
            if (st !== 'extracted') {
                setError('Required fields are still missing: supplier, invoice number and total amount.');
                setBusy(null);
                return;
            }
            setBusy('Running match, tax and risk checks (the local AI writes the explanations, this can take a minute)...');
            setResult(await api(`/invoices/${up.invoice_id}/process`, { method: 'POST' }));
            window.dispatchEvent(new Event('review-changed'));
        } catch (e) { setError(msg(e)); }
        setBusy(null);
    }

    const conf = up ? Math.round((up.confidence ?? 0) * 100) : 0;

    // Hide a warning once the officer has edited the field it is about.
    const shownWarnings: string[] = (up?.warnings ?? []).filter((w: string) =>
        !Object.keys(touched).some((k) => touched[k] && w.startsWith(k + ' ')) &&
        !(w.startsWith('Net amount') && (touched.total_amount || touched.tax_amount)));

    return (
        <div className="page page-enter">
            <section className="opening compact-opening">
                <div>
                    <p>Upload an invoice to extract, match, tax-check and risk-check it. Approved invoices get a voucher.</p>
                </div>
            </section>

            <input ref={fileRef} type="file" accept=".pdf,.png,.jpg,.jpeg,.txt,.eml" style={{ display: 'none' }}
                onChange={(e) => { const f = e.target.files?.[0]; if (f) onFile(f); e.target.value = ''; }} />

            <ErrorBox text={error} />

            {busy && (
                <section className="panel" style={{ marginBottom: 16 }}>
                    <div className="panel-heading"><div><span className="eyebrow">Working</span><h3>{busy}</h3></div>
                        <Badge tone="warning">Please wait</Badge></div>
                </section>
            )}

            {!up && !busy && (
                <button className="upload-zone" type="button" onClick={() => fileRef.current?.click()}>
                    <strong>Choose an invoice file</strong>
                    <p>PDF, PNG, JPG, TXT or EML (max 10 MB)</p>
                    <span className="action action-primary">Browse files from computer</span>
                </button>
            )}

            {up && (
                <section className="document-review" style={{
                    display: 'grid', alignItems: 'start', gap: 20,
                    // before the result: one panel, centred. After the result: two equal columns.
                    gridTemplateColumns: result ? 'repeat(auto-fit, minmax(340px, 1fr))' : 'minmax(0, 760px)',
                    justifyContent: result ? undefined : 'center',
                }}>
                    <div className="panel extracted">
                        <div className="panel-heading">
                            <div><span className="eyebrow">Extracted data · invoice #{up.invoice_id}</span><h3>Review fields</h3></div>
                            <div style={{ display: 'flex', gap: 8 }}>
                                <Badge tone={conf >= 80 ? 'success' : 'warning'}>{conf}% confidence</Badge>
                                {up.llm_used && <Badge tone="info">AI-assisted</Badge>}
                            </div>
                        </div>

                        {status === 'manual_queue' && (
                            <p style={{ fontSize: 12.5, color: '#9b6b00', margin: '0 0 12px', padding: PAD, lineHeight: 1.5 }}>
                                Some required fields could not be read or verified. Check them below, then press Process.
                            </p>
                        )}
                        {shownWarnings.length > 0 && (
                            <div role="alert" style={{
                                margin: '0 30px 14px', padding: '10px 14px', border: '1px solid #e0c98a',
                                background: '#fff8e6', color: '#7a5a00', borderRadius: 4, fontSize: 12.5, lineHeight: 1.5
                            }}>
                                <strong>Please check against the document:</strong>
                                <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
                                    {shownWarnings.map((w, i) => <li key={i}>{w}</li>)}
                                </ul>
                            </div>
                        )}

                        {FIELD_DEFS.map(([k, label, type]) => (
                            <label key={k} className="field">
                                <span>{label}</span>
                                <div>
                                    <input type={type === 'number' ? 'text' : type} value={form[k] ?? ''}
                                        disabled={!!result}
                                        style={up.field_checks?.[k] === false && !touched[k]
                                            ? { borderColor: '#c0392b', background: '#fdf0f0' } : undefined}
                                        onChange={(e) => {
                                            setForm({ ...form, [k]: e.target.value });
                                            setTouched({ ...touched, [k]: true });
                                            setDirty(true);
                                        }} />
                                </div>
                            </label>
                        ))}
                        <label className="field">
                            <span>Category</span>
                            <div>
                                <select value={category} disabled={!!result}
                                    onChange={(e) => { setCategory(e.target.value); setDirty(true); }}>
                                    <option value="goods">Goods</option>
                                    <option value="services">Services</option>
                                    <option value="utility">Utility bill</option>
                                </select>
                            </div>
                        </label>

                        {!result && (
                            <div style={{ display: 'flex', gap: 8, padding: '16px 30px 26px' }}>
                                <Btn kind="primary" onClick={processNow} disabled={!!busy}>Process invoice</Btn>
                                <Btn kind="quiet" onClick={() => { reset(); fileRef.current?.click(); }} disabled={!!busy}>Upload another</Btn>
                            </div>
                        )}
                    </div>

                    {result && (
                        <div className="panel">
                            <div className="panel-heading">
                                <div><span className="eyebrow">Decision</span>
                                    <h3>{result.status === 'approved' ? 'Approved for payment'
                                        : result.status === 'pending_review' ? 'Sent to review queue'
                                            : result.status === 'blocked' ? 'Blocked'
                                                : result.status === 'closed' ? 'Nothing payable, closed'
                                                    : result.status === 'stuck' ? 'Stuck, retry from the Review queue'
                                                        : result.status}</h3></div>
                                <Badge tone={toneOf(result.status)}>{result.status}</Badge>
                            </div>

                            <div style={{ padding: '0 30px 26px' }}>
                                <p style={{ fontSize: 13, lineHeight: 1.6, margin: '0 0 6px' }}>{result.reason}</p>
                                <p style={{ fontSize: 11.5, color: 'var(--muted)', margin: '0 0 16px' }}>Rule applied: {result.rule_applied}</p>

                                {result.match && (
                                    <div style={CHECK_ROW}>
                                        <Badge tone={toneOf(result.match.status)}>Match: {result.match.status}</Badge>
                                        <p style={CHECK_TEXT}>{result.match.details}</p>
                                    </div>
                                )}
                                {result.tax && (
                                    <div style={CHECK_ROW}>
                                        <Badge tone={toneOf(result.tax.status)}>Tax: {result.tax.status}</Badge>
                                        <p style={CHECK_TEXT}>{result.tax.explanation}{' '}
                                            <small style={SOURCE}>({result.tax.explained_by === 'ollama' ? 'explained by local AI' : 'template text'})</small></p>
                                    </div>
                                )}
                                {result.risk && (
                                    <div style={CHECK_ROW}>
                                        <Badge tone={toneOf(result.risk.flag)}>Risk: {result.risk.score} ({result.risk.flag})</Badge>
                                        <p style={CHECK_TEXT}>{result.risk.explanation}{' '}
                                            <small style={SOURCE}>({result.risk.explained_by === 'ollama' ? 'explained by local AI' : 'template text'})</small></p>
                                    </div>
                                )}

                                {result.voucher && (
                                    <div style={{ marginTop: 16, padding: 14, border: '1px solid var(--line)', borderRadius: 4 }}>
                                        <span className="eyebrow">Voucher</span>
                                        <h3 style={{ margin: '4px 0' }}>{result.voucher.voucher_number}</h3>
                                        <p style={{ margin: 0, fontSize: 12.5 }}>Amount: <strong>{money(result.voucher.amount)}</strong></p>
                                        <p style={{ margin: '6px 0 12px', fontSize: 11, wordBreak: 'break-all', color: 'var(--muted)' }}>
                                            SHA-256: {result.voucher.batch_hash}</p>
                                        <Btn kind="primary" onClick={() =>
                                            downloadFile(`/payments/${result.voucher.payment_id}/file`, `${result.voucher.voucher_number}.csv`)
                                                .catch((e) => setError(msg(e)))}>Download payment file</Btn>
                                    </div>
                                )}

                                <div style={{ marginTop: 18 }}>
                                    <Btn kind="quiet" onClick={reset}>Process another invoice</Btn>
                                </div>
                            </div>
                        </div>
                    )}
                </section>
            )}
        </div>
    );
}

// 2) Review queue: stuck invoices (GET /invoices?status=stuck, POST /invoices/{id}/process),
//    flagged invoices (GET /review/flagged, POST /review/{id}/decision)
export function LiveReview() {
    const [items, setItems] = useState<any[]>([]);
    const [stuck, setStuck] = useState<any[]>([]);
    const [retryingId, setRetryingId] = useState<number | null>(null);
    const [retryMsg, setRetryMsg] = useState<string | null>(null);
    const [sel, setSel] = useState(0);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const [done, setDone] = useState<any>(null);
    const [rejecting, setRejecting] = useState(false);
    const [reason, setReason] = useState('');
    const [busy, setBusy] = useState(false);

    async function loadStuck() {
        try { setStuck(await api('/invoices?status=stuck')); } catch (e) { setError(msg(e)); }
    }

    async function load() {
        setLoading(true);
        try { setItems(await api('/review/flagged')); setSel(0); } catch (e) { setError(msg(e)); }
        await loadStuck();
        setLoading(false);
    }
    useEffect(() => { load(); }, []);

    const cur = items[sel];

    // R6_timeout means at least one agent failed; a failed agent has no result (null).
    const failedAgents = cur && cur.decision?.rule_applied === 'R6_timeout'
        ? (/did not respond:\s*([a-z, ]+)/i.exec(cur.decision?.reason ?? '')?.[1]?.trim().replace(/\.$/, '') || 'unknown')
        : '';

    async function retry(id: number) {
        setRetryingId(id); setError(null); setRetryMsg(null);
        try {
            const r = await api(`/invoices/${id}/process`, { method: 'POST' });
            setRetryMsg(`Invoice #${id}: ${r.status}. ${r.reason ?? ''}`);
            window.dispatchEvent(new Event('review-changed'));
            await load();
        } catch (e) { setError(msg(e)); }
        setRetryingId(null);
    }

    async function decide(decision: 'approve' | 'reject') {
        if (!cur) return;
        setBusy(true); setError(null);
        try {
            const r = await api(`/review/${cur.id}/decision`, {
                method: 'POST', json: decision === 'reject' ? { decision, reason: reason.trim() } : { decision },
            });
            setDone(r); setRejecting(false); setReason('');
            window.dispatchEvent(new Event('review-changed'));
            await load();
        } catch (e) { setError(msg(e)); }
        setBusy(false);
    }

    return (
        <div className="page page-enter">
            <section className="opening compact-opening">
                <div>
                    <p className="date">{items.length} open items</p>
                    <p>Invoices that need your decision before payment.</p>
                </div>
                <Btn kind="quiet" onClick={load}>Refresh</Btn>
            </section>

            <ErrorBox text={error} />

            {retryMsg && (
                <div style={{
                    margin: '0 0 14px', padding: '10px 14px', border: '1px solid #a9c4af',
                    background: 'var(--green-soft)', color: 'var(--green)', borderRadius: 4, fontSize: 12.5
                }}>{retryMsg}</div>
            )}

            {stuck.length > 0 && (
                <div className="panel" style={{ marginBottom: 16 }}>
                    <div className="panel-heading">
                        <div><span className="eyebrow">Needs attention</span><h3>Stuck invoices ({stuck.length})</h3></div>
                        <Badge tone="warning">An agent failed</Badge>
                    </div>
                    <p style={{ fontSize: 12.5, margin: 0, padding: '0 30px 12px' }}>
                        These invoices could not finish processing. Press Retry. If it fails again, the invoice moves to the review queue below.
                    </p>
                    {stuck.map((it) => (
                        <div key={it.id} style={{
                            display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                            gap: 12, padding: '10px 30px', borderTop: '1px solid var(--line)'
                        }}>
                            <span style={{ fontSize: 13 }}>
                                <strong>{it.vendor_name ?? 'Unknown supplier'}</strong>{' '}
                                <small style={{ color: 'var(--muted)' }}>{it.invoice_number ?? `Invoice #${it.id}`}</small>
                            </span>
                            <span style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                                <strong>{it.total_amount == null ? '-' : money(it.total_amount)}</strong>
                                <Btn kind="primary" onClick={() => retry(it.id)} disabled={retryingId !== null}>
                                    {retryingId === it.id ? 'Retrying...' : 'Retry'}
                                </Btn>
                            </span>
                        </div>
                    ))}
                </div>
            )}

            {done && (
                <div style={{
                    margin: '0 0 14px', padding: '10px 14px', border: '1px solid #a9c4af',
                    background: 'var(--green-soft)', color: 'var(--green)', borderRadius: 4, fontSize: 12.5
                }}>
                    Invoice #{done.invoice_id} {done.status}.{' '}
                    {done.voucher && <>Voucher <strong>{done.voucher.voucher_number}</strong> issued (hash {done.voucher.batch_hash.slice(0, 12)}…){' '}
                        <button type="button" className="action action-quiet" onClick={() =>
                            downloadFile(`/payments/${done.voucher.payment_id}/file`, `${done.voucher.voucher_number}.csv`)
                                .catch((e) => setError(msg(e)))}>Download</button></>}
                </div>
            )}

            {loading ? <p>Loading...</p> : items.length === 0 ? (
                <div className="panel"><p style={{ margin: 0, padding: '18px 30px', fontSize: 13 }}>Nothing is waiting for review.</p></div>
            ) : (
                <section className="review-layout">
                    <div className="review-list">
                        {items.map((it, i) => (
                            <button key={it.id} type="button" className={`review-row ${sel === i ? 'selected' : ''}`}
                                onClick={() => { setSel(i); setDone(null); }}>
                                <span><strong>{it.vendor_name}</strong><small>{it.invoice_number}</small></span>
                                <strong>{money(it.total_amount)}</strong>
                            </button>
                        ))}
                    </div>

                    {cur && (
                        <div className="panel review-detail">
                            <div className="panel-heading">
                                <div>
                                    <Badge tone="warning">{cur.decision?.rule_applied ?? 'Needs review'}</Badge>
                                    <h3>{cur.vendor_name} · {cur.invoice_number}</h3>
                                </div>
                                <strong>{money(cur.total_amount)}</strong>
                            </div>

                            {failedAgents && (
                                <div role="alert" style={{
                                    margin: '0 0 12px', padding: '10px 14px', border: '1px solid #e5b4b4',
                                    background: '#fdf0f0', color: '#9b1c1c', borderRadius: 4, fontSize: 12.5
                                }}>
                                    <strong>Warning: agent(s) failed: {failedAgents}.</strong>{' '}
                                    Their checks did not run.{' '}
                                    {failedAgents.includes('risk') && 'Duplicate and blacklisted-vendor checks were skipped. '}
                                    Please verify these manually before approving.
                                </div>
                            )}

                            <div className="evidence">
                                <div className="evidence-score">{cur.risk?.risk_score ?? '-'}</div>
                                <div>
                                    <strong>Why it was sent to you</strong>
                                    <p>{cur.decision?.reason}</p>
                                </div>
                            </div>

                            {cur.risk && <p style={{ fontSize: 12.5 }}><Badge tone={toneOf(cur.risk.flag_type)}>Risk {cur.risk.risk_score} ({cur.risk.flag_type})</Badge> {cur.risk.explanation}</p>}
                            {cur.tax && <p style={{ fontSize: 12.5 }}><Badge tone={toneOf(cur.tax.decision_status)}>Tax: {cur.tax.decision_status}</Badge> {cur.tax.explanation}</p>}
                            {cur.match && <p style={{ fontSize: 12.5 }}><Badge tone={toneOf(cur.match.match_status)}>Match: {cur.match.match_status}</Badge> {cur.match.details}</p>}
                            {cur.tax?.clause_id && (
                                <div className="clause"><small>Tax clause</small><p>{cur.tax.clause_id} · knowledge base {cur.tax.kb_version}</p></div>
                            )}

                            <div className="decision-actions">
                                <Btn onClick={() => setRejecting(true)} disabled={busy}>Reject with reason</Btn>
                                <Btn kind="primary" onClick={() => decide('approve')} disabled={busy}>Approve payment</Btn>
                            </div>
                        </div>
                    )}
                </section>
            )}

            {rejecting && cur && (
                <div className="modal-backdrop" onClick={() => setRejecting(false)}>
                    <div className="modal-card" onClick={(e) => e.stopPropagation()}>
                        <div className="modal-header"><div><Badge tone="warning">Reject payment</Badge>
                            <h3>Reason is required</h3>
                            <small style={{ color: 'var(--muted)' }}>{cur.vendor_name} · {cur.invoice_number}</small></div></div>
                        <div className="modal-body">
                            <textarea className="reason-textarea" value={reason} onChange={(e) => setReason(e.target.value)}
                                placeholder="e.g. Bank account not verified with the supplier" />
                        </div>
                        <div className="modal-footer">
                            <Btn onClick={() => setRejecting(false)}>Cancel</Btn>
                            <Btn kind="primary" disabled={!reason.trim() || busy} onClick={() => decide('reject')}>Confirm rejection</Btn>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

// 3) Reconciliation: upload statement, list, dispute email
export function LiveReconcile() {
    const fileRef = useRef<HTMLInputElement>(null);
    const [rows, setRows] = useState<any[]>([]);
    const [summary, setSummary] = useState<Record<string, number> | null>(null);
    // Extra info from the upload response: rows skipped as already imported, and parser notes (OCR / sign guesses).
    const [info, setInfo] = useState<{ skipped: number; notes: string[] } | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [mail, setMail] = useState<any>(null);
    const [copied, setCopied] = useState(false);

    async function load() {
        try { setRows(await api('/reconciliation')); } catch (e) { setError(msg(e)); }
    }
    useEffect(() => { load(); }, []);

    async function onFile(file: File) {
        setBusy(true); setError(null); setMail(null); setSummary(null); setInfo(null);
        try {
            const fd = new FormData();
            fd.append('file', file);
            const r = await api('/reconciliation/upload', { method: 'POST', form: fd });
            setSummary(r.summary ?? {});
            setInfo({ skipped: r.skipped ?? 0, notes: r.notes ?? [] });
            await load();
        } catch (e) { setError(msg(e)); }
        setBusy(false);
    }

    async function draft(id: number) {
        setError(null); setCopied(false);
        try { setMail(await api('/reconciliation/dispute-email', { method: 'POST', json: { reconciliation_id: id } })); }
        catch (e) { setError(msg(e)); }
    }

    // mailto: only works if the computer has a default email app. Webmail links work in any browser.
    const mailTo: string = mail
        ? (mail.to ?? (mail.mailto ? decodeURIComponent(String(mail.mailto).slice(7).split('?')[0]) : ''))
        : '';
    const gmailUrl = mail
        ? `https://mail.google.com/mail/?view=cm&fs=1&to=${encodeURIComponent(mailTo)}` +
          `&su=${encodeURIComponent(mail.subject)}&body=${encodeURIComponent(mail.body)}`
        : '';
    const outlookUrl = mail
        ? `https://outlook.live.com/mail/0/deeplink/compose?to=${encodeURIComponent(mailTo)}` +
          `&subject=${encodeURIComponent(mail.subject)}&body=${encodeURIComponent(mail.body)}`
        : '';

    const label: Record<string, string> = {
        matched: 'Matched', amount_mismatch: 'Amount mismatch',
        unmatched_bank: 'Not in our records', unmatched_ledger: 'Not on bank statement',
        credit_entry: 'Money received (not a payment)',
    };

    return (
        <div className="page page-enter">
            <section className="opening compact-opening">
                <div style={{ maxWidth: 640 }}>
                    <p style={{ margin: 0 }}>Match your bank statement with issued vouchers. Upload a CSV, Excel, PDF or a scan.</p>
                    <details style={{ marginTop: 8 }}>
                        <summary style={{ cursor: 'pointer', fontSize: 12.5, color: 'var(--muted)' }}>File format help</summary>
                        <ul style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 12.5, lineHeight: 1.6, color: 'var(--muted)' }}>
                            <li>CSV / Excel columns: date, description, amount (or debit and credit), reference.</li>
                            <li>Payments made are negative (e.g. -11800). Money received is positive.</li>
                            <li>PDF / scan: each transaction line needs a date and an amount with 2 decimals.</li>
                        </ul>
                    </details>
                </div>
                <div style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                    <Btn kind="primary" onClick={() => fileRef.current?.click()} disabled={busy}>{busy ? 'Importing...' : 'Import statement'}</Btn>
                </div>
            </section>
            <input ref={fileRef} type="file" accept=".csv,.xlsx,.pdf,.png,.jpg,.jpeg" style={{ display: 'none' }}
                onChange={(e) => { const f = e.target.files?.[0]; if (f) onFile(f); e.target.value = ''; }} />

            <ErrorBox text={error} />

            {summary && Object.keys(summary).length > 0 && (
                <div style={{ margin: '0 0 14px', display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    {Object.entries(summary).map(([k, v]) => (
                        <Badge key={k} tone={toneOf(k)}>{label[k] ?? k}: {v}</Badge>
                    ))}
                </div>
            )}

            {info && (() => {
                const nothingNew = !summary || Object.keys(summary).length === 0;
                const notes = nothingNew ? [] : info.notes;     // OCR notes only matter when rows were added
                if (info.skipped === 0 && notes.length === 0) return null;
                return (
                    <div role="status" style={{
                        margin: '0 0 14px', padding: '10px 14px', border: '1px solid #e0c98a',
                        background: '#fff8e6', color: '#7a5a00', borderRadius: 4, fontSize: 12.5, lineHeight: 1.55
                    }}>
                        {info.skipped > 0 && (
                            <div>{nothingNew
                                ? `Nothing new to import: all ${info.skipped} row(s) were already imported.`
                                : `${info.skipped} row(s) were already imported and skipped.`}</div>
                        )}
                        {notes.map((n, i) => <div key={i}>{n}</div>)}
                    </div>
                );
            })()}

            <div className="panel">
                <div className="panel-heading"><div><span className="eyebrow">Results</span><h3>Reconciliation records</h3></div>
                    <Btn kind="quiet" onClick={load}>Refresh</Btn></div>
                {rows.length === 0 ? <p style={{ margin: 0 }}>No statement imported yet.</p> : (
                    <div className="statement-table-wrapper">
                        <table className="statement-table">
                            <thead><tr><th>Status</th><th>Voucher</th><th>Bank reference</th><th>Voucher amount</th><th>Bank amount</th><th>Difference</th><th /></tr></thead>
                            <tbody>
                                {rows.map((r) => (
                                    <tr key={r.id}>
                                        <td><Badge tone={toneOf(r.match_status)}>{label[r.match_status] ?? r.match_status}</Badge></td>
                                        <td>{r.payment?.voucher_number ?? '-'}</td>
                                        <td>{r.bank?.reference_number ?? '-'}</td>
                                        <td>{r.payment ? money(r.payment.amount) : '-'}</td>
                                        <td>{r.bank ? money(r.bank.amount) : '-'}</td>
                                        <td>{money(r.discrepancy_amount)}</td>
                                        <td>{r.match_status !== 'matched' && r.payment_id
                                            ? <Btn kind="quiet" onClick={() => draft(r.id)}>Draft dispute email</Btn> : null}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                )}
            </div>

            {mail && (
                <div className="modal-backdrop" onClick={() => setMail(null)}>
                    <div className="modal-card" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
                        <div className="modal-header"><div><Badge tone="warning">Dispute email</Badge><h3>{mail.subject}</h3></div></div>
                        <div className="modal-body">
                            <textarea className="reason-textarea" rows={10} readOnly value={mail.body} />
                        </div>
                        <div className="modal-footer">
                            <Btn onClick={() => { navigator.clipboard.writeText(`${mail.subject}\n\n${mail.body}`); setCopied(true); }}>
                                {copied ? 'Copied' : 'Copy draft'}</Btn>
                            <a className="action action-secondary" href={gmailUrl} target="_blank" rel="noreferrer">Open in Gmail</a>
                            <a className="action action-secondary" href={outlookUrl} target="_blank" rel="noreferrer">Open in Outlook</a>
                            {mail.mailto && <a className="action action-quiet" href={mail.mailto}>Email app</a>}
                            <Btn kind="primary" onClick={() => setMail(null)}>Close</Btn>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

// 4) Reports and forecast: POST /reports/generate, POST /ledger
type Tab = 'Summary' | 'Profit & loss' | 'Balance sheet' | 'Forecast' | 'Budget';

const METHOD_LABEL: Record<string, string> = {
    linear_trend: 'Linear trend', moving_average: 'Moving average', seasonal_trend: 'Seasonal trend', prophet: 'Prophet',
};

const label = (k: string) => (k.charAt(0).toUpperCase() + k.slice(1)).replace(/_/g, ' ');

const toggleBtn = { display: 'inline-block', cursor: 'pointer', fontSize: 12.5, fontWeight: 600, padding: '9px 16px',
    border: '1px solid #0b3d78', borderRadius: 4, color: '#0b3d78', background: '#fff' } as const;

export function LiveReports() {
    const [from, setFrom] = useState('');
    const [to, setTo] = useState('');
    const [rep, setRep] = useState<any>(null);
    const [tab, setTab] = useState<Tab>('Summary');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [le, setLe] = useState({ entry_date: '', entry_type: 'revenue', category: 'sales', amount: '' });
    const [leMsg, setLeMsg] = useState<string | null>(null);

    async function generate() {
        setBusy(true); setError(null);
        try {
            const json: Record<string, string> = {};
            if (from) json.from_date = from;
            if (to) json.to_date = to;
            setRep(await api('/reports/generate', { method: 'POST', json }));
        } catch (e) { setError(msg(e)); }
        setBusy(false);
    }

    const [bg, setBg] = useState({ month: '', category: 'goods', amount: '' });
    const [bgMsg, setBgMsg] = useState<string | null>(null);

    async function saveBudget() {
        setBgMsg(null); setError(null);
        try {
            await api('/budgets', { method: 'POST', json: { ...bg, amount: Number(bg.amount) } });
            setBgMsg('Budget saved. Generate the report again to see the variance.');
            setBg({ ...bg, amount: '' });
        } catch (e) { setError(msg(e)); }
    }

    const [ob, setOb] = useState({ section: 'asset', name: '', amount: '' });
    const [obMsg, setObMsg] = useState<string | null>(null);

    async function saveOpening() {
        setObMsg(null); setError(null);
        try {
            await api('/opening-balances', { method: 'POST', json: { ...ob, amount: Number(ob.amount) } });
            setObMsg('Opening balance saved. Generate the report again to include it.');
            setOb({ ...ob, name: '', amount: '' });
        } catch (e) { setError(msg(e)); }
    }

    async function addLedger() {
        setLeMsg(null); setError(null);
        try {
            await api('/ledger', { method: 'POST', json: { ...le, amount: Number(le.amount) } });
            setLeMsg('Ledger entry saved. Generate the report again to include it.');
            setLe({ ...le, amount: '' });
        } catch (e) { setError(msg(e)); }
    }

    const pnl = rep?.pnl;
    const bs = rep?.balance_sheet;
    const fc = rep?.forecast;

    return (
        <div className="page page-enter">
            <section className="opening compact-opening">
                <div>
                    <p>Performance and forecast, built from the ledger. Leave the dates empty to use all data.</p>
                </div>
            </section>

            <ErrorBox text={error} />

            <div className="panel" style={{ marginBottom: 16 }}>
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                    <label className="field"><span>From</span><div><input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></div></label>
                    <label className="field"><span>To</span><div><input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></div></label>
                    <Btn kind="primary" onClick={generate} disabled={busy}>{busy ? 'Generating...' : 'Generate report'}</Btn>
                </div>
                <details style={{ marginTop: 12 }}>
                    <summary style={toggleBtn}>+ Add a ledger entry (revenue or expense)</summary>
                    <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginTop: 10 }}>
                        <label className="field"><span>Date</span><div><input type="date" value={le.entry_date} onChange={(e) => setLe({ ...le, entry_date: e.target.value })} /></div></label>
                        <label className="field"><span>Type</span><div>
                            <select value={le.entry_type} onChange={(e) => setLe({ ...le, entry_type: e.target.value })}>
                                <option value="revenue">Revenue</option><option value="expense">Expense</option></select></div></label>
                        <label className="field"><span>Category</span><div><input value={le.category} onChange={(e) => setLe({ ...le, category: e.target.value })} /></div></label>
                        <label className="field"><span>Amount</span><div><input value={le.amount} onChange={(e) => setLe({ ...le, amount: e.target.value })} /></div></label>
                        <Btn onClick={addLedger} disabled={!le.entry_date || !le.amount}>Save entry</Btn>
                    </div>
                    {leMsg && <p style={{ fontSize: 12, color: 'var(--green)' }}>{leMsg}</p>}
                </details>
                <details style={{ marginTop: 12 }}>
                    <summary style={toggleBtn}>+ Set a monthly expense budget</summary>
                    <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginTop: 10 }}>
                        <label className="field"><span>Month</span><div><input type="month" value={bg.month} onChange={(e) => setBg({ ...bg, month: e.target.value })} /></div></label>
                        <label className="field"><span>Category</span><div><input value={bg.category} onChange={(e) => setBg({ ...bg, category: e.target.value })} /></div></label>
                        <label className="field"><span>Budget amount</span><div><input value={bg.amount} onChange={(e) => setBg({ ...bg, amount: e.target.value })} /></div></label>
                        <Btn onClick={saveBudget} disabled={!bg.month || !bg.category || !bg.amount}>Save budget</Btn>
                    </div>
                    {bgMsg && <p style={{ fontSize: 12, color: 'var(--green)' }}>{bgMsg}</p>}
                </details>
                <details style={{ marginTop: 12 }}>
                    <summary style={toggleBtn}>+ Set an opening balance (equipment, inventory, loan...)</summary>
                    <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginTop: 10 }}>
                        <label className="field"><span>Section</span><div>
                            <select value={ob.section} onChange={(e) => setOb({ ...ob, section: e.target.value })}>
                                <option value="asset">Asset</option><option value="liability">Liability</option></select></div></label>
                        <label className="field"><span>Name</span><div><input value={ob.name} onChange={(e) => setOb({ ...ob, name: e.target.value })} /></div></label>
                        <label className="field"><span>Amount</span><div><input value={ob.amount} onChange={(e) => setOb({ ...ob, amount: e.target.value })} /></div></label>
                        <Btn onClick={saveOpening} disabled={!ob.name || !ob.amount}>Save balance</Btn>
                    </div>
                    {obMsg && <p style={{ fontSize: 12, color: 'var(--green)' }}>{obMsg}</p>}
                </details>
            </div>

            {!rep ? <p style={{ fontSize: 13 }}>Press “Generate report” to see the figures.</p> : (
                <>
                    <div className="report-tabs">
                        {(['Summary', 'Profit & loss', 'Balance sheet', 'Forecast', 'Budget'] as Tab[]).map((t) => (
                            <button key={t} type="button" className={tab === t ? 'active' : ''} onClick={() => setTab(t)}>{t}</button>
                        ))}
                    </div>

                    {tab === 'Summary' && (
                        <section className="panel summary-copy">
                            <span className="eyebrow">Management summary · period {rep.period}</span>
                            <h3>{money(pnl.net_profit)} net {pnl.net_profit >= 0 ? 'profit' : 'loss'}</h3>
                            <p>{rep.summary}</p>
                        </section>
                    )}

                    {tab === 'Profit & loss' && (
                        <div className="statement-panel"><div className="statement-table-wrapper">
                            <table className="statement-table">
                                <thead><tr><th>Line item</th><th>Amount</th></tr></thead>
                                <tbody>
                                    <tr className="subtotal-row"><td>Revenue</td><td>{money(pnl.revenue)}</td></tr>
                                    <tr className="section-header"><td colSpan={2}>Expenses by category</td></tr>
                                    {Object.entries(pnl.expenses_by_category as Record<string, number>).map(([k, v]) => (
                                        <tr key={k}><td>{k}</td><td>{money(v)}</td></tr>
                                    ))}
                                    <tr className="subtotal-row"><td>Total expenses</td><td>{money(pnl.expenses)}</td></tr>
                                    <tr className="total-row"><td>Net profit</td><td>{money(pnl.net_profit)}</td></tr>
                                </tbody>
                            </table></div></div>
                    )}

                    {tab === 'Balance sheet' && (
                        <div className="statement-panel"><div className="statement-table-wrapper">
                            <table className="statement-table">
                                <thead><tr><th>Item</th><th>Amount</th></tr></thead>
                                <tbody>
                                    <tr className="section-header"><td colSpan={2}>Assets</td></tr>
                                    {Object.entries(bs.assets as Record<string, number>).map(([k, v]) => (
                                        <tr key={k}><td>{label(k)}</td><td>{money(v)}</td></tr>
                                    ))}
                                    <tr className="subtotal-row"><td>Total assets</td><td>{money(bs.total_assets)}</td></tr>
                                    <tr className="section-header"><td colSpan={2}>Liabilities</td></tr>
                                    {Object.entries(bs.liabilities as Record<string, number>).map(([k, v]) => (
                                        <tr key={k}><td>{label(k)}</td><td>{money(v)}</td></tr>
                                    ))}
                                    <tr className="subtotal-row"><td>Total liabilities</td><td>{money(bs.total_liabilities)}</td></tr>
                                    <tr className="section-header"><td colSpan={2}>Equity</td></tr>
                                    <tr><td>Opening capital</td><td>{money(bs.equity_breakdown.opening_capital)}</td></tr>
                                    <tr><td>Retained earnings</td><td>{money(bs.equity_breakdown.retained_earnings)}</td></tr>
                                    <tr className="total-row"><td>Equity</td><td>{money(bs.equity)}</td></tr>
                                </tbody>
                            </table>
                            <p style={{ fontSize: 11.5, color: 'var(--muted)', padding: '8px 12px' }}>{bs.note}</p></div></div>
                    )}

                    {tab === 'Budget' && (
                        <div className="statement-panel"><div className="statement-table-wrapper">
                            <table className="statement-table">
                                <thead><tr><th>Category</th><th>Budget</th><th>Actual</th><th>Variance</th><th>Status</th></tr></thead>
                                <tbody>
                                    {(rep.budget_variance ?? []).map((r: any) => (
                                        <tr key={r.category}>
                                            <td>{r.category}</td><td>{money(r.budget)}</td><td>{money(r.actual)}</td>
                                            <td style={{ color: r.variance >= 0 ? 'var(--green)' : '#9b1c1c' }}>{money(r.variance)}</td>
                                            <td>{r.status === 'over' ? 'Over budget' : r.status === 'within' ? `Within (${r.used_percent}% used)` : 'No budget set'}</td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                            {!rep.budget_variance?.length && <p style={{ fontSize: 12.5, padding: '8px 12px' }}>No budget for this period. Set one above, then generate the report again.</p>}
                        </div></div>
                    )}

                    {tab === 'Forecast' && (
                        <div className="statement-panel">
                            <div className="forecast-grid">
                                <div className="forecast-card"><span className="eyebrow">Method</span>
                                    <strong style={{ fontSize: 18 }}>{METHOD_LABEL[fc.method] ?? 'No data'}</strong>
                                    <p>{fc.note}</p></div>
                                {fc.values.map((v: number, i: number) => (
                                    <div className="forecast-card" key={i}><span className="eyebrow">Next month +{i + 1}</span>
                                        <strong style={{ color: v >= 0 ? 'var(--green)' : '#9b1c1c' }}>{money(v)}</strong>
                                        <p>Expected net cash flow</p></div>
                                ))}
                            </div>
                        </div>
                    )}
                </>
            )}
        </div>
    );
}

// 5) Due soon / overdue panel (GET /invoices/due-soon)
export function DueSoonPanel() {
    const [items, setItems] = useState<any[]>([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);

    async function load() {
        try { setItems(await api('/invoices/due-soon?days=7')); setError(null); }
        catch (e) { setError(msg(e)); }
        setLoading(false);
    }
    useEffect(() => { load(); }, []);

    const overdueCount = items.filter((i) => i.overdue).length;

    return (
        <section className="panel transactions" style={{ marginBottom: 16 }}>
            <div className="panel-heading">
                <div><span className="eyebrow">Payments</span><h3>Due soon and overdue</h3></div>
                {overdueCount > 0
                    ? <Badge tone="warning">{overdueCount} overdue</Badge>
                    : <Badge tone="success">None overdue</Badge>}
            </div>
            {error && <div style={{ padding: '0 30px' }}><ErrorBox text={error} /></div>}
            {loading ? <p style={{ margin: 0, padding: '16px 30px' }}>Loading...</p> : items.length === 0 ? (
                <p style={{ margin: 0, padding: '16px 30px', fontSize: 12.5 }}>
                    No invoices are due in the next 7 days.</p>
            ) : (
                <div className="table">
                    <div className="table-row table-head">
                        <span>Supplier</span>
                        <span>Reference</span>
                        <span>Due</span>
                        <span>Status</span>
                        <span>Amount</span>
                    </div>
                    {items.map((it) => (
                        <div key={it.id} className="table-row">
                            <strong>{it.vendor_name ?? 'Unknown supplier'}</strong>
                            <span>{it.invoice_number ?? `#${it.id}`}</span>
                            <span>{it.due_date ?? '-'}</span>
                            <span>
                                <Badge tone={it.overdue ? 'warning' : 'info'}>
                                    {it.overdue ? `${Math.abs(it.days_left)} day(s) overdue`
                                        : it.days_left === 0 ? 'Due today' : `Due in ${it.days_left} day(s)`}
                                </Badge>
                            </span>
                            <strong>{it.total_amount == null ? '-' : money(it.total_amount)}</strong>
                        </div>
                    ))}
                </div>
            )}
        </section>
    );
}
