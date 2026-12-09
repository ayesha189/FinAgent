// src/pages/admin/VendorTemplatesPage.tsx
// Vendor-specific invoice templates (FR-TP-04): known vendors are read with these patterns first.
import React, { useEffect, useRef, useState } from 'react';
import { api, ApiError } from '../../utils/api';
import {
  AdminPageHead,
  AdminPanel,
  AdminPanelHead,
  AdminBadge,
  AdminButton,
  AdminFeedback,
  AdminEmptyState,
  AdminToggle,
} from './AdminUI';

type Patterns = Record<string, string>;

interface Template {
  id: number;
  vendor_name: string;
  patterns: Patterns;
  active: boolean;
  source?: 'admin' | 'system';
  status?: 'ready' | 'suggested' | 'dismissed';
  learned_from?: number | null;
  updated_at?: string | null;
}

interface Selection {
  start: number;
  text: string;
}

interface TestResult {
  vendor_found: boolean;
  applies: boolean;
  fields: Record<string, string | null>;
}

const FIELDS: { key: string; label: string; help: string }[] = [
  { key: 'invoice_number', label: 'Invoice number', help: 'for example AT-1042' },
  { key: 'invoice_date', label: 'Invoice date', help: 'for example 15/03/2026' },
  { key: 'due_date', label: 'Due date', help: 'for example 14/04/2026' },
  { key: 'total_amount', label: 'Total amount', help: 'the final amount to pay' },
  { key: 'tax_amount', label: 'Tax amount', help: 'the sales tax / GST figure' },
  { key: 'po_number', label: 'PO number', help: 'for example PO-7788' },
];

const input: React.CSSProperties = {
  width: '100%',
  padding: '9px 11px',
  border: '1px solid #b9c4d3',
  borderRadius: 7,
  background: '#fff',
  color: '#14243a',
  fontSize: 13,
  fontFamily: 'inherit',
};
const mono: React.CSSProperties = { ...input, fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 12.5 };
const label: React.CSSProperties = { display: 'block', fontSize: 12.5, fontWeight: 600, marginBottom: 5 };
const muted: React.CSSProperties = { fontSize: 12.5, color: 'var(--text-muted)', lineHeight: 1.5 };
const stepNo: React.CSSProperties = {
  display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: 22, height: 22,
  borderRadius: '50%', background: '#0B2546', color: '#fff', fontSize: 12, fontWeight: 700, marginRight: 8,
};

const errMsg = (e: unknown) => (e instanceof ApiError ? e.message : 'Something went wrong. Please try again.');
const emptyPatterns = (): Patterns => Object.fromEntries(FIELDS.map((f) => [f.key, '']));

export const VendorTemplatesPage: React.FC = () => {
  const [templates, setTemplates] = useState<Template[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [feedback, setFeedback] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);

  const [editing, setEditing] = useState(false);
  const [isNew, setIsNew] = useState(true);
  const [name, setName] = useState('');
  const [patterns, setPatterns] = useState<Patterns>(emptyPatterns());
  const [previews, setPreviews] = useState<Record<string, string | null>>({});
  const [active, setActive] = useState(true);
  const [sample, setSample] = useState('');
  const [sel, setSel] = useState<Selection | null>(null);
  const [note, setNote] = useState('');
  const [fieldError, setFieldError] = useState<{ key: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [reading, setReading] = useState(false);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const load = async () => {
    try {
      setTemplates(await api<Template[]>('/admin/vendor-templates'));
    } catch (e) {
      setFeedback({ tone: 'error', text: errMsg(e) });
    } finally {
      setLoaded(true);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const filled = (p: Patterns) =>
    Object.fromEntries(Object.entries(p).filter(([, v]) => v.trim() !== '')) as Patterns;

  const resetEditor = (t?: Template) => {
    setIsNew(!t);
    setName(t ? t.vendor_name : '');
    setPatterns({ ...emptyPatterns(), ...(t ? t.patterns : {}) });
    setPreviews({});
    setActive(t ? (t.status === 'suggested' ? true : t.active) : true); // reviewing a suggestion: saving approves it
    setSample('');
    setSel(null);
    setNote('');
    setFieldError(null);
    setEditing(true);
  };

  // ---- sample text -------------------------------------------------------
  const readSelection = () => {
    const el = taRef.current;
    if (!el || el.selectionEnd <= el.selectionStart) return setSel(null);
    setSel({ start: el.selectionStart, text: el.value.slice(el.selectionStart, el.selectionEnd) });
  };

  const uploadSample = async (file: File) => {
    setReading(true);
    setNote('');
    setFeedback(null);
    try {
      const form = new FormData();
      form.append('file', file);
      const res = await api<{ text: string; ocr_used: boolean; vendor_guess: string | null }>(
        '/admin/vendor-templates/read-sample',
        { method: 'POST', form },
      );
      setSample(res.text);
      setSel(null);
      setPreviews({});
      if (isNew && !name.trim() && res.vendor_guess) setName(res.vendor_guess);
      setNote(
        res.ocr_used
          ? 'This file was scanned, so the text was read with OCR. Check that the values look right before you pick them.'
          : '',
      );
    } catch (e) {
      setNote(errMsg(e));
    } finally {
      setReading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  // ---- picking values ----------------------------------------------------
  const pick = async (key: string) => {
    setFieldError(null);
    if (!sel || !sel.text.trim()) {
      return setFieldError({ key, text: 'First highlight the value in the invoice text above, then press this button.' });
    }
    setBusy(true);
    try {
      const res = await api<{ pattern: string; value: string }>('/admin/vendor-templates/from-selection', {
        method: 'POST',
        json: { vendor_name: name.trim(), field: key, selected: sel.text, sample_text: sample, start: sel.start },
      });
      setPatterns((p) => ({ ...p, [key]: res.pattern }));
      setPreviews((p) => ({ ...p, [key]: res.value }));
    } catch (e) {
      setFieldError({ key, text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  const clearField = (key: string) => {
    setPatterns((p) => ({ ...p, [key]: '' }));
    setPreviews((p) => {
      const next = { ...p };
      delete next[key];
      return next;
    });
    setFieldError(null);
  };

  const useAsVendor = () => {
    if (sel && sel.text.trim()) setName(sel.text.replace(/\s+/g, ' ').trim());
  };

  const checkAll = async () => {
    setFieldError(null);
    if (!sample.trim()) return setNote('Add a sample invoice first.');
    if (name.trim().length < 2) return setNote('Enter the vendor name first.');
    if (Object.keys(filled(patterns)).length === 0) return setNote('Pick at least one value first.');
    setBusy(true);
    setNote('');
    try {
      const res = await api<TestResult>('/admin/vendor-templates/test', {
        method: 'POST',
        json: { vendor_name: name.trim(), patterns: filled(patterns), sample_text: sample },
      });
      setPreviews(res.fields);
      setNote(
        Object.values(res.fields).every((v) => v !== null)
          ? 'All picked fields were read correctly from this sample.'
          : 'Some fields could not be read from this sample. Pick them again.',
      );
    } catch (e) {
      setNote(errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    setFeedback(null);
    if (name.trim().length < 2) return setFeedback({ tone: 'error', text: 'Enter the vendor name.' });
    if (Object.keys(filled(patterns)).length === 0)
      return setFeedback({ tone: 'error', text: 'Pick at least one value from the sample invoice.' });
    setBusy(true);
    try {
      await api('/admin/vendor-templates', {
        method: 'PUT',
        json: { vendor_name: name.trim(), patterns: filled(patterns), active },
      });
      setFeedback({ tone: 'success', text: `Template for ${name.trim()} saved.` });
      setEditing(false);
      await load();
    } catch (e) {
      setFeedback({ tone: 'error', text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  const decide = async (t: Template, what: 'activate' | 'dismiss') => {
    setFeedback(null);
    setBusy(true);
    try {
      await api(`/admin/vendor-templates/${t.id}/${what}`, { method: 'POST' });
      setFeedback({
        tone: 'success',
        text: what === 'activate' ? `Template for ${t.vendor_name} is now active.` : `Suggestion for ${t.vendor_name} dismissed.`,
      });
      await load();
    } catch (e) {
      setFeedback({ tone: 'error', text: errMsg(e) });
    } finally {
      setBusy(false);
    }
  };

  const suggested = templates.filter((t) => t.status === 'suggested');
  const saved = templates.filter((t) => t.status !== 'suggested' && t.status !== 'dismissed');

  const toggle = async (t: Template, next: boolean) => {
    setFeedback(null);
    try {
      await api('/admin/vendor-templates', {
        method: 'PUT',
        json: { vendor_name: t.vendor_name, patterns: t.patterns, active: next },
      });
      setTemplates((list) => list.map((x) => (x.id === t.id ? { ...x, active: next } : x)));
    } catch (e) {
      setFeedback({ tone: 'error', text: errMsg(e) });
    }
  };

  const vendorMissing = !!sample.trim() && name.trim().length >= 2 && !sample.toLowerCase().includes(name.trim().toLowerCase());
  const pickedCount = Object.keys(filled(patterns)).length;

  return (
    <div className="page">
      <AdminPageHead
        title="Vendor Invoice Templates"
        subtitle="Known vendors are read with these templates first. The language model runs only if a required field is still missing."
        actions={
          !editing && (
            <AdminButton icon="plus" kind="primary" onClick={() => resetEditor()}>
              Add template
            </AdminButton>
          )
        }
      />

      {feedback && (
        <div style={{ marginBottom: 14 }}>
          <AdminFeedback tone={feedback.tone}>{feedback.text}</AdminFeedback>
        </div>
      )}

      {!editing && suggested.length > 0 && (
        <AdminPanel style={{ marginBottom: 18 }}>
          <AdminPanelHead
            eyebrow="Needs your approval"
            title="Suggested by the system"
            action={<AdminBadge tone="warning">{suggested.length} waiting</AdminBadge>}
          />
          <p style={{ ...muted, margin: '0 24px 8px' }}>
            These vendors had several approved invoices with the same layout. A suggestion is not used until you activate
            it. Every rule below read the correct value on all of the invoices it was learned from.
          </p>
          {suggested.map((t) => (
            <div key={t.id} style={{ padding: '14px 24px', borderTop: '1px solid var(--line, #dde3ec)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
                <div>
                  <strong>{t.vendor_name}</strong>
                  <small style={{ color: 'var(--text-muted)', marginLeft: 8 }}>
                    learned from {t.learned_from ?? '?'} approved invoices
                  </small>
                </div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <AdminButton disabled={busy} onClick={() => void decide(t, 'dismiss')}>
                    Dismiss
                  </AdminButton>
                  <AdminButton disabled={busy} onClick={() => resetEditor(t)}>
                    Review and edit
                  </AdminButton>
                  <AdminButton kind="primary" disabled={busy} onClick={() => void decide(t, 'activate')}>
                    Activate
                  </AdminButton>
                </div>
              </div>
              <div style={{ marginTop: 10, display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                {FIELDS.filter((f) => t.patterns[f.key]).map((f) => (
                  <AdminBadge key={f.key} tone="neutral">
                    {f.label}
                  </AdminBadge>
                ))}
              </div>
              <details style={{ marginTop: 8 }}>
                <summary style={{ ...muted, cursor: 'pointer' }}>Show technical patterns</summary>
                <div style={{ marginTop: 6, display: 'grid', gap: 4 }}>
                  {FIELDS.filter((f) => t.patterns[f.key]).map((f) => (
                    <div key={f.key} style={{ display: 'flex', gap: 10, alignItems: 'baseline', flexWrap: 'wrap' }}>
                      <span style={{ fontSize: 12, fontWeight: 600, minWidth: 110 }}>{f.label}</span>
                      <code style={{ fontSize: 11.5 }}>{t.patterns[f.key]}</code>
                    </div>
                  ))}
                </div>
              </details>
            </div>
          ))}
        </AdminPanel>
      )}

      {editing && (
        <AdminPanel style={{ marginBottom: 18 }}>
          <AdminPanelHead
            title={isNew ? 'New template' : `Edit template: ${name}`}
            action={
              <AdminButton onClick={() => setEditing(false)} disabled={busy}>
                Cancel
              </AdminButton>
            }
          />
          <div style={{ padding: '4px 24px 24px' }}>
            {/* STEP 1: sample */}
            <h3 style={{ fontSize: 14, margin: '4px 0 4px' }}>
              <span style={stepNo}>1</span>Add a sample invoice from this vendor
            </h3>
            <p style={{ ...muted, margin: '0 0 10px' }}>
              Upload the invoice (PDF, photo or text file) and the text appears below. You can also paste the text yourself.
            </p>
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
              <input
                ref={fileRef}
                type="file"
                accept=".pdf,.png,.jpg,.jpeg,.txt,.eml"
                style={{ display: 'none' }}
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void uploadSample(f);
                }}
              />
              <AdminButton disabled={reading || busy} onClick={() => fileRef.current?.click()}>
                {reading ? 'Reading file...' : 'Upload invoice file'}
              </AdminButton>
              {note && <span style={{ ...muted, color: note.startsWith('All picked') ? '#067647' : '#b54708' }}>{note}</span>}
            </div>
            <textarea
              ref={taRef}
              style={{ ...mono, minHeight: 190, resize: 'vertical', lineHeight: 1.55 }}
              value={sample}
              placeholder={'The invoice text appears here.\nOr paste it:\n\nAlpha Traders\nInvoice No: AT-1042\nDate: 15/03/2026\nGrand Total: 23,600.00'}
              onChange={(e) => {
                setSample(e.target.value);
                setSel(null);
              }}
              onSelect={readSelection}
              onMouseUp={readSelection}
              onKeyUp={readSelection}
            />
            <div style={{ ...muted, marginTop: 6, minHeight: 20 }}>
              {sel && sel.text.trim() ? (
                <>
                  Highlighted: <code style={{ background: '#fff4c2', padding: '1px 6px', borderRadius: 4 }}>{sel.text.trim().slice(0, 60)}</code>
                </>
              ) : (
                'Tip: drag your mouse over a value in the text to highlight it.'
              )}
            </div>

            {/* STEP 2: vendor */}
            <h3 style={{ fontSize: 14, margin: '20px 0 4px' }}>
              <span style={stepNo}>2</span>Vendor name
            </h3>
            <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', flexWrap: 'wrap' }}>
              <div style={{ flex: '1 1 300px' }}>
                <input
                  style={{ ...input, background: isNew ? '#fff' : '#eef2f7' }}
                  value={name}
                  readOnly={!isNew}
                  placeholder="Exactly as printed on the invoice, e.g. Alpha Traders"
                  onChange={(e) => setName(e.target.value)}
                />
                <small style={{ color: 'var(--text-muted)', fontSize: 11.5 }}>
                  The template is used only when this name appears in the invoice text.
                </small>
              </div>
              {isNew && (
                <AdminButton disabled={!sel || !sel.text.trim()} onClick={useAsVendor}>
                  Use highlighted text as vendor name
                </AdminButton>
              )}
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, paddingTop: 6 }}>
                <AdminToggle checked={active} label="Template active" onChange={setActive} />
                <span style={{ fontSize: 13 }}>{active ? 'Active' : 'Inactive'}</span>
              </div>
            </div>
            {vendorMissing && (
              <div style={{ marginTop: 10 }}>
                <AdminFeedback tone="warning">
                  This vendor name does not appear in the sample text, so on a real invoice the template would not be used.
                </AdminFeedback>
              </div>
            )}

            {/* STEP 3: fields */}
            <h3 style={{ fontSize: 14, margin: '22px 0 4px' }}>
              <span style={stepNo}>3</span>Pick the values
            </h3>
            <p style={{ ...muted, margin: '0 0 10px' }}>
              For each field: highlight its value in the text above, then press <b>Use highlighted text</b>. Fields you
              skip are read the normal way. Invoice number and total are the most useful.
            </p>
            <div style={{ border: '1px solid var(--line, #dde3ec)', borderRadius: 8 }}>
              {FIELDS.map((f, i) => {
                const has = (patterns[f.key] ?? '').trim() !== '';
                const value = previews[f.key];
                return (
                  <div
                    key={f.key}
                    style={{
                      display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap', padding: '10px 14px',
                      borderTop: i ? '1px solid var(--line, #dde3ec)' : 'none',
                    }}
                  >
                    <div style={{ width: 150 }}>
                      <div style={{ fontSize: 13, fontWeight: 600 }}>{f.label}</div>
                      <small style={{ color: 'var(--text-muted)', fontSize: 11.5 }}>{f.help}</small>
                    </div>
                    <div style={{ flex: '1 1 160px', minWidth: 140 }}>
                      {!has ? (
                        <AdminBadge tone="neutral">Not set</AdminBadge>
                      ) : value ? (
                        <span>
                          <AdminBadge tone="success">Reads</AdminBadge> <code style={{ marginLeft: 6 }}>{value}</code>
                        </span>
                      ) : value === null ? (
                        <AdminBadge tone="warning">Not found in this sample</AdminBadge>
                      ) : (
                        <AdminBadge tone="info">Saved rule</AdminBadge>
                      )}
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <AdminButton disabled={busy || !sample.trim()} onClick={() => void pick(f.key)}>
                        {has ? 'Pick again' : 'Use highlighted text'}
                      </AdminButton>
                      {has && (
                        <AdminButton kind="quiet" disabled={busy} onClick={() => clearField(f.key)}>
                          Remove
                        </AdminButton>
                      )}
                    </div>
                    {fieldError?.key === f.key && (
                      <div style={{ flexBasis: '100%', color: '#b42318', fontSize: 12.5 }}>{fieldError.text}</div>
                    )}
                  </div>
                );
              })}
            </div>

            <div style={{ display: 'flex', gap: 10, marginTop: 12, alignItems: 'center', flexWrap: 'wrap' }}>
              <AdminButton disabled={busy || pickedCount === 0 || !sample.trim()} onClick={checkAll}>
                Check all on this sample
              </AdminButton>
              <span style={muted}>{pickedCount} of {FIELDS.length} fields picked</span>
            </div>

            <details style={{ marginTop: 16 }}>
              <summary style={{ ...muted, cursor: 'pointer' }}>Advanced: view or edit the patterns by hand (optional)</summary>
              <p style={{ ...muted, margin: '8px 0' }}>
                Each pattern is a regular expression with exactly one capture group <code>( ... )</code> around the value.
              </p>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 12 }}>
                {FIELDS.map((f) => (
                  <div key={f.key}>
                    <label style={label}>{f.label}</label>
                    <input
                      style={mono}
                      value={patterns[f.key] ?? ''}
                      maxLength={200}
                      onChange={(e) => {
                        setPatterns({ ...patterns, [f.key]: e.target.value });
                        setPreviews((p) => {
                          const next = { ...p };
                          delete next[f.key];
                          return next;
                        });
                      }}
                    />
                  </div>
                ))}
              </div>
            </details>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 22 }}>
              <AdminButton onClick={() => setEditing(false)} disabled={busy}>
                Cancel
              </AdminButton>
              <AdminButton kind="primary" onClick={save} disabled={busy}>
                Save template
              </AdminButton>
            </div>
          </div>
        </AdminPanel>
      )}

      <AdminPanel>
        <AdminPanelHead
          eyebrow="Known vendors"
          title="Saved templates"
          action={<AdminBadge tone="info">{saved.length} total</AdminBadge>}
        />
        {!loaded ? (
          <div style={{ padding: '8px 24px 24px', color: 'var(--text-muted)', fontSize: 13 }}>Loading...</div>
        ) : saved.length === 0 ? (
          <AdminEmptyState
            title="No templates yet"
            text="Add a template for a vendor whose invoices keep the same layout: upload one sample invoice and highlight the values. Those invoices are then read without the AI model."
          />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Vendor</th>
                  <th>Source</th>
                  <th>Fields covered</th>
                  <th>Active</th>
                  <th>Last updated</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {saved.map((t) => (
                  <tr key={t.id}>
                    <td>
                      <strong>{t.vendor_name}</strong>
                    </td>
                    <td>
                      <AdminBadge tone={t.source === 'system' ? 'info' : 'neutral'}>
                        {t.source === 'system' ? 'System, approved' : 'Admin'}
                      </AdminBadge>
                    </td>
                    <td>
                      <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                        {FIELDS.filter((f) => t.patterns[f.key]).map((f) => (
                          <AdminBadge key={f.key} tone="neutral">
                            {f.label}
                          </AdminBadge>
                        ))}
                      </div>
                    </td>
                    <td>
                      <AdminToggle
                        checked={t.active}
                        label={`${t.vendor_name} active`}
                        onChange={(v) => void toggle(t, v)}
                      />
                    </td>
                    <td>{t.updated_at ? new Date(t.updated_at).toLocaleDateString() : '-'}</td>
                    <td>
                      <AdminButton onClick={() => resetEditor(t)}>Edit</AdminButton>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </AdminPanel>
    </div>
  );
};

export default VendorTemplatesPage;
