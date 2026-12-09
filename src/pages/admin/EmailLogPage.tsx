// src/pages/admin/EmailLogPage.tsx
// Record of every email the system sent: who got it, what it said, and whether it was delivered.
import React, { useEffect, useState } from 'react';
import { api } from '../../utils/api';
import { AdminPageHead, AdminPanel, AdminPanelHead, AdminBadge, AdminButton, AdminEmptyState } from './AdminUI';

interface EmailRow {
  id: number;
  kind: string;
  recipients: string;
  subject: string;
  sent_by: string | null;
  body: string | null;
  status: 'sent' | 'failed';
  error: string | null;
  sent_at: string;
}

const KIND_LABEL: Record<string, string> = {
  registration_decision: 'Registration decision',
  admin_notice: 'Admin notice',
  password_reset: 'Password reset',
};

const EmailLogPage: React.FC = () => {
  const [rows, setRows] = useState<EmailRow[]>([]);
  const [filter, setFilter] = useState<'all' | 'sent' | 'failed'>('all');
  const [open, setOpen] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    setLoading(true);
    try {
      setRows(await api<EmailRow[]>(`/admin/emails${filter === 'all' ? '' : `?status=${filter}`}`));
      setError(null);
    } catch (e: any) {
      setError(e?.message ?? 'Could not load the email log');
    }
    setLoading(false);
  }
  useEffect(() => { load(); }, [filter]);

  return (
    <div className="page page-enter">
      <AdminPageHead
        title="Email Log"
        subtitle="Every email sent by FinAgent, with its recipient, content and delivery status."
        actions={<AdminButton onClick={load}>Refresh</AdminButton>}
      />
      <AdminPanel>
        <AdminPanelHead
          eyebrow="Notifications"
          title="Sent emails"
          action={
            <select value={filter} onChange={(e) => setFilter(e.target.value as any)}>
              <option value="all">All</option>
              <option value="sent">Sent</option>
              <option value="failed">Failed</option>
            </select>
          }
        />
        {error && <p style={{ color: '#9b1c1c', padding: '0 20px' }}>{error}</p>}
        {loading ? <p style={{ padding: '0 20px' }}>Loading...</p> : rows.length === 0 ? (
          <AdminEmptyState title="No emails yet" text="Emails appear here after a registration, an approval or a password reset." />
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="data-table" style={{ width: '100%' }}>
              <thead>
                <tr><th>Time</th><th>To</th><th>Type</th><th>Sent by</th><th>Subject</th><th>Status</th><th></th></tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <React.Fragment key={r.id}>
                    <tr>
                      <td>{new Date(r.sent_at).toLocaleString()}</td>
                      <td>{r.recipients}</td>
                      <td>{KIND_LABEL[r.kind] ?? r.kind}</td>
                      <td>{r.sent_by ?? '-'}</td>
                      <td>{r.subject}</td>
                      <td><AdminBadge tone={r.status === 'sent' ? 'success' : 'danger'}>{r.status === 'sent' ? 'Sent' : 'Failed'}</AdminBadge></td>
                      <td><AdminButton onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? 'Hide' : 'View'}</AdminButton></td>
                    </tr>
                    {open === r.id && (
                      <tr>
                        <td colSpan={7}>
                          {r.error && <p style={{ color: '#9b1c1c' }}><strong>Error:</strong> {r.error}</p>}
                          <pre style={{ whiteSpace: 'pre-wrap', margin: 0 }}>{r.body ?? 'Content is not stored for password reset emails.'}</pre>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </AdminPanel>
    </div>
  );
};

export default EmailLogPage;
