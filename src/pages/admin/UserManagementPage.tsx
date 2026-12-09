// src/pages/admin/UserManagementPage.tsx
// Implements FR-UM-02, FR-UM-04, UC-7, Table 6, and Table 18 of the FinAgent SRS.
import React, { useEffect, useState } from 'react';
import { AdminIcon } from './AdminIcons';
import {
  cacheLocalComplaint,
  readLocalComplaints,
  saveLocalComplaints,
  type ComplaintRecord,
} from '../../utils/complaints';
import {
  AdminPageHead,
  AdminStatCard,
  AdminPanel,
  AdminPanelHead,
  AdminBadge,
  AdminButton,
  AdminFeedback,
  AdminEmptyState,
} from './AdminUI';

const API_URL = (import.meta.env.VITE_API_URL as string | undefined) ?? 'http://localhost:8000';

const complaintRecipientLabels: Record<ComplaintRecord['recipient'], string> = {
  admin: 'Admin',
  ayesha: 'Ayesha Rauf · ayesharauf.189@gmail.com',
  both: 'Admin and Ayesha Rauf',
};

export interface SystemUser {
  id: string;
  dbId?: number;
  name: string;
  initials: string;
  email: string;
  role: 'Finance Officer' | 'Auditor' | 'Administrator';
  status: 'Active' | 'Blocked' | 'Pending';
  registered: string;
  login: string;
}

const ROLE_FROM_API: Record<string, SystemUser['role']> = {
  finance_officer: 'Finance Officer',
  auditor: 'Auditor',
  administrator: 'Administrator',
};

const ROLE_TO_API: Record<SystemUser['role'], string> = {
  'Finance Officer': 'finance_officer',
  Auditor: 'auditor',
  Administrator: 'administrator',
};

const STATUS_FROM_API: Record<string, SystemUser['status']> = {
  active: 'Active',
  blocked: 'Blocked',
  pending: 'Pending',
};


// Contact form sends "Subject: xyz\n\nmessage". Split it so each part can be styled on its own.
const splitComplaint = (raw: string) => {
  const m = /^\s*subject:\s*([^\n]*)\n*([\s\S]*)$/i.exec(raw ?? '');
  return m ? { subject: m[1].trim(), body: m[2].trim() } : { subject: '', body: (raw ?? '').trim() };
};

const complaintInitials = (name: string) =>
  (name || '?').split(' ').map((p) => p[0]).slice(0, 2).join('').toUpperCase();

type ComplaintItem = ComplaintRecord & { status?: 'open' | 'resolved' };

const ComplaintCard: React.FC<{
  complaint: ComplaintItem;
  onResolve: (c: ComplaintItem, status: 'open' | 'resolved') => void;
  onDelete: (c: ComplaintItem) => void;
  busy: boolean;
}> = ({ complaint, onResolve, onDelete, busy }) => {
  const { subject, body } = splitComplaint(complaint.message);
  const resolved = complaint.status === 'resolved';
  const synced = !String(complaint.complaint_id).startsWith('local-');   // unsynced ones are not on the server yet
  return (
    <article
      style={{
        display: 'flex',
        gap: 12,
        alignItems: 'flex-start',
        padding: '12px 18px',
        borderTop: '1px solid var(--line)',
      }}
    >
      <span className="avatar" style={{ flexShrink: 0 }}>{complaintInitials(complaint.name)}</span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'baseline' }}>
          <div style={{ minWidth: 0 }}>
            <strong style={{ fontSize: 13 }}>{complaint.name}</strong>
            <small style={{ color: 'var(--text-muted)', fontSize: 11, marginLeft: 8 }}>
              {complaint.email}
            </small>
          </div>
          <small style={{ color: 'var(--text-muted)', fontSize: 11, whiteSpace: 'nowrap' }}>
            {new Date(complaint.created_at).toLocaleString()}
          </small>
        </div>
        {subject && (
          <div style={{ fontSize: 12.5, fontWeight: 600, margin: '5px 0 0' }}>{subject}</div>
        )}
        {body && (
          <p
            style={{
              fontSize: 12.5,
              lineHeight: 1.5,
              color: 'var(--text-muted)',
              margin: '3px 0 0',
              whiteSpace: 'pre-wrap',
              overflowWrap: 'anywhere',
            }}
          >
            {body}
          </p>
        )}
        <div style={{ marginTop: 7, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <AdminBadge tone="info">To: {complaintRecipientLabels[complaint.recipient]}</AdminBadge>
          {resolved && <AdminBadge tone="success">Resolved</AdminBadge>}
          <span style={{ flex: 1 }} />
          {synced ? (
            <>
              <AdminButton
                disabled={busy}
                onClick={() => onResolve(complaint, resolved ? 'open' : 'resolved')}
              >
                {resolved ? 'Reopen' : 'Mark resolved'}
              </AdminButton>
              {resolved && (
                <AdminButton disabled={busy} kind="danger" onClick={() => onDelete(complaint)}>
                  Delete
                </AdminButton>
              )}
            </>
          ) : (
            <small style={{ color: 'var(--text-muted)', fontSize: 11 }}>Not synced to server yet</small>
          )}
        </div>
      </div>
    </article>
  );
};

export const UserManagementPage: React.FC = () => {
  const [users, setUsers] = useState<SystemUser[]>([]);
  const [search, setSearch] = useState('');
  const [roleFilter, setRoleFilter] = useState('All roles');
  const [statusFilter, setStatusFilter] = useState('All statuses');
  const [rejectEmail, setRejectEmail] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState('');
  const [feedback, setFeedback] = useState('');
  const [complaints, setComplaints] = useState<ComplaintItem[]>(readLocalComplaints);
  const [complaintFilter, setComplaintFilter] = useState<'open' | 'resolved'>('open');
  const [busyComplaint, setBusyComplaint] = useState<string | number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ComplaintItem | null>(null);
  const [complaintsNotice, setComplaintsNotice] = useState('');
  const [showAddModal, setShowAddModal] = useState(false);
  const [modalError, setModalError] = useState('');
  const [newUser, setNewUser] = useState({
    name: '',
    email: '',
    password: '',
    role: 'Finance Officer' as SystemUser['role'],
  });

  const loadUsers = async () => {
    try {
      const token = localStorage.getItem('finagent_token') ?? sessionStorage.getItem('finagent_token') ?? '';
      const res = await fetch(`${API_URL}/admin/users`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!res.ok) throw new Error('Request failed');
      const data = await res.json();
      setUsers(
        data
          .filter((u: { status: string }) => STATUS_FROM_API[u.status])
          .map((u: { id: number; name: string; email: string; role: string; status: string; created_at: string }) => ({
            id: `USR-${String(u.id).padStart(3, '0')}`,
            dbId: u.id,
            name: u.name,
            initials: u.name
              .split(' ')
              .map((p) => p[0])
              .slice(0, 2)
              .join('')
              .toUpperCase(),
            email: u.email,
            role: ROLE_FROM_API[u.role] ?? 'Finance Officer',
            status: STATUS_FROM_API[u.status],
            registered: new Date(u.created_at).toLocaleDateString(),
            login: u.status === 'pending' ? 'Pending activation' : '—',
          })),
      );
    } catch {
      setFeedback('Could not load users. Is the backend running, and are you signed in as an administrator?');
    }
  };

  useEffect(() => {
    void loadUsers();
  }, []);

  const pendingApprovals = users.filter((u) => u.status === 'Pending');

  useEffect(() => {
    let active = true;

    async function loadComplaints() {
      try {
        const token = localStorage.getItem('finagent_token') ?? '';
        const response = await fetch(`${API_URL}/admin/complaints`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!response.ok) throw new Error('Complaint inbox unavailable');

        let records: ComplaintRecord[] = await response.json();
        const localOnly = readLocalComplaints().filter(
          (complaint) => typeof complaint.complaint_id === 'string' && complaint.complaint_id.startsWith('local-'),
        );
        const unsynced: ComplaintRecord[] = [];
        for (const complaint of localOnly) {
          const syncResponse = await fetch(`${API_URL}/auth/complaints`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              name: complaint.name,
              email: complaint.email,
              recipient: complaint.recipient,
              message: complaint.message,
            }),
          });
          if (!syncResponse.ok) {
            unsynced.push(complaint);
            continue;
          }

          const savedComplaint: ComplaintRecord = await syncResponse.json();
          saveLocalComplaints(
            readLocalComplaints().filter((record) => record.complaint_id !== complaint.complaint_id),
          );
          cacheLocalComplaint(savedComplaint);
        }

        if (localOnly.length > 0) {
          const refreshed = await fetch(`${API_URL}/admin/complaints`, {
            headers: { Authorization: `Bearer ${token}` },
          });
          if (!refreshed.ok) throw new Error('Complaint inbox unavailable');
          records = await refreshed.json();
        }

        if (!active) return;
        setComplaints([...unsynced, ...records]);
        saveLocalComplaints([...unsynced, ...records]);
        setComplaintsNotice(unsynced.length ? `${unsynced.length} saved message(s) could not be sent to the server.` : '');
      } catch {
        if (!active) return;
        const localRecords = readLocalComplaints();
        setComplaints(localRecords);
        setComplaintsNotice(
          localRecords.length > 0
            ? 'Showing locally saved complaints. The shared Admin inbox is unavailable.'
            : '',
        );
      }
    }

    void loadComplaints();
    return () => {
      active = false;
    };
  }, []);

  const openComplaints = complaints.filter((c) => c.status !== 'resolved');
  const resolvedComplaints = complaints.filter((c) => c.status === 'resolved');
  const shownComplaints = complaintFilter === 'open' ? openComplaints : resolvedComplaints;

  const complaintApi = async (id: string | number, method: 'PATCH' | 'DELETE', body?: object) => {
    const token = localStorage.getItem('finagent_token') ?? sessionStorage.getItem('finagent_token') ?? '';
    const res = await fetch(`${API_URL}/admin/complaints/${id}`, {
      method,
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : 'Request failed');
    }
    return res.json();
  };

  const handleResolveComplaint = async (c: ComplaintItem, status: 'open' | 'resolved') => {
    setBusyComplaint(c.complaint_id);
    try {
      const saved: ComplaintItem = await complaintApi(c.complaint_id, 'PATCH', { status });
      const next = complaints.map((x) => (x.complaint_id === c.complaint_id ? { ...x, ...saved } : x));
      setComplaints(next);
      saveLocalComplaints(next);
      setFeedback(status === 'resolved'
        ? 'Complaint marked as resolved. It is now in the Resolved tab.'
        : 'Complaint reopened.');
    } catch (e) {
      setFeedback(`Could not update complaint: ${(e as Error).message}`);
    } finally {
      setBusyComplaint(null);
    }
  };

  const handleDeleteComplaint = async () => {
    if (!deleteTarget) return;
    const c = deleteTarget;
    setBusyComplaint(c.complaint_id);
    try {
      await complaintApi(c.complaint_id, 'DELETE');
      const next = complaints.filter((x) => x.complaint_id !== c.complaint_id);
      setComplaints(next);
      saveLocalComplaints(next);
      setFeedback('Complaint deleted. The deletion is written to the audit log.');
    } catch (e) {
      setFeedback(`Could not delete complaint: ${(e as Error).message}`);
    } finally {
      setBusyComplaint(null);
      setDeleteTarget(null);
    }
  };

  const filteredUsers = users.filter((u) => {
    const matchSearch = `${u.name} ${u.email} ${u.id}`.toLowerCase().includes(search.toLowerCase());
    const matchRole = roleFilter === 'All roles' || u.role === roleFilter;
    const matchStatus = statusFilter === 'All statuses' || u.status === statusFilter;
    return matchSearch && matchRole && matchStatus;
  });

  const foCount = users.filter((u) => u.role === 'Finance Officer' && u.status === 'Active').length;
  const auditorCount = users.filter((u) => u.role === 'Auditor' && u.status === 'Active').length;
  const adminCount = users.filter((u) => u.role === 'Administrator').length;

  const callApi = async (path: string, method: string, body: object) => {
    const token = localStorage.getItem('finagent_token') ?? sessionStorage.getItem('finagent_token') ?? '';
    const res = await fetch(`${API_URL}${path}`, {
      method,
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : 'Request failed');
    }
  };

  const handleToggleBlock = async (email: string, currentStatus: SystemUser['status']) => {
    const target = users.find((u) => u.email === email);
    if (!target?.dbId) return;
    const next = currentStatus === 'Active' ? 'blocked' : 'active';
    try {
      await callApi(`/admin/users/${target.dbId}`, 'PATCH', { status: next });
      await loadUsers();
      setFeedback(`Account ${email} is now ${next}. The change is saved and written to the audit log.`);
    } catch (e) {
      setFeedback(`Could not update ${email}: ${(e as Error).message}`);
    }
  };

  const handleApprove = async (email: string) => {
    const target = users.find((u) => u.email === email);
    if (!target?.dbId) return;
    try {
      await callApi(`/admin/registrations/${target.dbId}`, 'PATCH', { decision: 'approve' });
      await loadUsers();
      setFeedback(`Registration for ${email} approved. They can sign in now.`);
    } catch (e) {
      setFeedback(`Could not approve ${email}: ${(e as Error).message}`);
    }
  };

  const handleReject = async (email: string) => {
    const target = users.find((u) => u.email === email);
    if (!target?.dbId) return;
    try {
            await callApi(`/admin/registrations/${target.dbId}`, 'PATCH', {
        decision: 'reject',
        reason: rejectReason.trim() || undefined,
      });
      await loadUsers();
      setRejectEmail(null);
      setRejectReason('');
      setFeedback(`Registration for ${email} rejected. They will see that it was not approved.`);
    } catch (e) {
      setFeedback(`Could not reject ${email}: ${(e as Error).message}`);
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newUser.name || !newUser.email || !newUser.password) return;
    setModalError('');
    try {
      await callApi('/admin/users', 'POST', {
        name: newUser.name,
        email: newUser.email,
        password: newUser.password,
        role: ROLE_TO_API[newUser.role],
      });
      await loadUsers();
      setShowAddModal(false);
      setNewUser({ name: '', email: '', password: '', role: 'Finance Officer' });
      setFeedback(`User ${newUser.name} (${newUser.role}) created and activated successfully (FR-UM-04).`);
    } catch (err) {
        setModalError(`Could not create user: ${(err as Error).message}`);
    }
  };

  return (
    <div className="page">
      {/* Page Header */}
      <AdminPageHead
        title="User Management & Role Permissions"
        actions={
            <AdminButton icon="plus" kind="primary" onClick={() => { setModalError(''); setShowAddModal(true); }}>
            Create User Account
          </AdminButton>
        }
      />

      {/* 5 KPI Stat Cards */}
      <div className="stat-grid five">
        <AdminStatCard
          detail="All registered accounts"
          icon="users"
          label="Total Users"
          value={String(users.length)}
        />
        <AdminStatCard
          detail="Invoices & Reconciliations"
          icon="user"
          label="Finance Officers"
          value={String(foCount)}
        />
        <AdminStatCard
          detail="Audit Trail & Read-Only"
          icon="eye"
          label="Auditors"
          value={String(auditorCount)}
        />
        <AdminStatCard
          detail="System configuration"
          icon="shield"
          label="Administrators"
          value={String(adminCount)}
        />
        <AdminStatCard
          detail="Awaiting review"
          icon="clock"
          label="Pending Approvals"
          tone={pendingApprovals.length > 0 ? 'warning' : 'info'}
          value={String(pendingApprovals.length)}
        />
      </div>

            {feedback && (
        <div style={{ marginBottom: 16 }}>
          <AdminFeedback tone={feedback.startsWith('Could not') ? 'error' : 'success'}>
            {feedback}
          </AdminFeedback>
        </div>
      )}

      <AdminPanel style={{ marginBottom: 18 }}>
        <AdminPanelHead
          action={<AdminBadge tone={openComplaints.length > 0 ? 'warning' : 'info'}>{openComplaints.length} open</AdminBadge>}
          eyebrow="Contact Us inbox"
          title="User Complaints"
        />
        {complaintsNotice && <AdminFeedback tone="warning">{complaintsNotice}</AdminFeedback>}
        <div style={{ display: 'flex', gap: 8, padding: '10px 18px', borderTop: '1px solid var(--line)' }}>
          <AdminButton
            kind={complaintFilter === 'open' ? 'primary' : 'secondary'}
            onClick={() => setComplaintFilter('open')}
          >
            Open ({openComplaints.length})
          </AdminButton>
          <AdminButton
            kind={complaintFilter === 'resolved' ? 'primary' : 'secondary'}
            onClick={() => setComplaintFilter('resolved')}
          >
            Resolved ({resolvedComplaints.length})
          </AdminButton>
        </div>
        {shownComplaints.length === 0 ? (
          <AdminEmptyState
            text={complaintFilter === 'open'
              ? 'Messages submitted through Contact Us will appear here.'
              : 'Complaints you mark as resolved will be kept here.'}
            title={complaintFilter === 'open' ? 'No open complaints' : 'No resolved complaints'}
          />
        ) : (
          <div style={{ maxHeight: 340, overflowY: 'auto' }}>
            {shownComplaints.map((complaint) => (
              <ComplaintCard
                key={complaint.complaint_id}
                busy={busyComplaint === complaint.complaint_id}
                complaint={complaint}
                onDelete={setDeleteTarget}
                onResolve={handleResolveComplaint}
              />
            ))}
          </div>
        )}
      </AdminPanel>

      {/* Pending Approvals Panel */}
      {pendingApprovals.length > 0 && (
        <AdminPanel style={{ marginBottom: 18 }}>
          <AdminPanelHead
            action={<AdminBadge tone="warning">Requires Action</AdminBadge>}
            title="Pending User Registration Approvals"
          />
          {pendingApprovals.map((req) => (
            <div key={req.email} className="approval-row">
              <span className="row-symbol">
                <AdminIcon name="user" />
              </span>
              <div>
                <strong>{req.name}</strong>
                <p>
                  {req.email} · Applied for <b>{req.role}</b> role · {req.registered}
                </p>
              </div>
              <AdminButton onClick={() => setRejectEmail(req.email)}>Reject</AdminButton>
              <AdminButton kind="primary" onClick={() => handleApprove(req.email)}>
                Approve & Activate
              </AdminButton>

              {rejectEmail === req.email && (
                <div className="reject-box">
                  <label>
                    <span>Rejection Reason (Logged for audit)</span>
                    <textarea
                      placeholder="e.g. Unverified employee ID or unauthorized role request"
                      value={rejectReason}
                      onChange={(e) => setRejectReason(e.target.value)}
                    />
                  </label>
                  <AdminButton onClick={() => setRejectEmail(null)}>Cancel</AdminButton>
                  <AdminButton kind="danger" onClick={() => handleReject(req.email)}>
                    Confirm Rejection
                  </AdminButton>
                </div>
              )}
            </div>
          ))}
        </AdminPanel>
      )}

      {/* System Users Table */}
      <AdminPanel style={{ marginBottom: 18 }}>
        <AdminPanelHead
          eyebrow="Active Accounts"
          title="System Users Directory"
        />

        <div className="filter-bar">
          <label className="search-field">
            <AdminIcon name="search" size={16} />
            <input
              placeholder="Search user by name, email, or ID..."
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </label>
          <select value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)}>
            <option>All roles</option>
            <option>Finance Officer</option>
            <option>Auditor</option>
            <option>Administrator</option>
          </select>
          <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option>All statuses</option>
            <option>Active</option>
            <option>Blocked</option>
            <option>Pending</option>
          </select>
        </div>

        {filteredUsers.length === 0 ? (
          <AdminEmptyState
            text="Try adjusting your search query or filters."
            title="No users matched criteria"
          />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>User & ID</th>
                  <th>Assigned Role</th>
                  <th>Account Status</th>
                  <th>Registered</th>
                  <th>Last Session</th>
                  <th>Access Controls</th>
                </tr>
              </thead>
              <tbody>
                {filteredUsers.map((u) => (
                  <tr key={u.email}>
                    <td data-label="User">
                      <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
                        <span className="avatar">{u.initials}</span>
                        <div>
                          <strong>{u.name}</strong>
                          <small style={{ color: 'var(--text-muted)', display: 'block' }}>
                            {u.email} · {u.id}
                          </small>
                        </div>
                      </div>
                    </td>
                    <td data-label="Role">
                      <AdminBadge
                        tone={
                          u.role === 'Administrator'
                            ? 'warning'
                            : u.role === 'Finance Officer'
                              ? 'info'
                              : 'success'
                        }
                      >
                        {u.role}
                      </AdminBadge>
                    </td>
                    <td data-label="Status">
                      <AdminBadge
                        tone={
                          u.status === 'Active'
                            ? 'success'
                            : u.status === 'Pending'
                              ? 'warning'
                              : 'danger'
                        }
                      >
                        {u.status}
                      </AdminBadge>
                    </td>
                    <td data-label="Registered">{u.registered}</td>
                    <td data-label="Last login">{u.login}</td>
                    <td data-label="Actions">
                      {u.role !== 'Administrator' && u.status !== 'Pending' && (
                        <AdminButton
                          kind={u.status === 'Active' ? 'danger' : 'secondary'}
                          onClick={() => handleToggleBlock(u.email, u.status)}
                        >
                          {u.status === 'Active' ? 'Block Account' : 'Unblock Account'}
                        </AdminButton>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </AdminPanel>

      {/* Delete complaint confirmation */}
      {deleteTarget && (
        <div className="modal-backdrop">
          <div className="modal" style={{ width: 'min(420px, 100%)' }}>
            <h2>Delete this complaint?</h2>
            <p>
              The complaint from <b>{deleteTarget.name}</b> will be removed permanently. This cannot be
              undone, but the deletion is recorded in the audit log.
            </p>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 20 }}>
              <AdminButton onClick={() => setDeleteTarget(null)}>Cancel</AdminButton>
              <AdminButton kind="danger" onClick={handleDeleteComplaint}>Delete</AdminButton>
            </div>
          </div>
        </div>
      )}

      {/* Create User Modal */}
      {showAddModal && (
        <div className="modal-backdrop">
          <div className="modal" style={{ width: 'min(460px, 100%)' }}>
            <span className="modal-icon">
              <AdminIcon name="user" />
            </span>
            <h2>Create New User Account</h2>
            <p>
              Provision a new account with role-based access. Passwords are encrypted with bcrypt
              and authenticated via JWT (FR-UM-01).
            </p>
              {modalError && (
              <div style={{ marginTop: 12 }}>
                <AdminFeedback tone="error">{modalError}</AdminFeedback>
              </div>
            )}
            <form onSubmit={handleCreateUser} style={{ marginTop: 14 }}>
              <div className="form-grid" style={{ padding: 0 }}>
                <label className="field full">
                  <span>Full Name *</span>
                  <input
                    required
                    placeholder="e.g. Shahbaz Sharif"
                    type="text"
                    value={newUser.name}
                    onChange={(e) => setNewUser({ ...newUser, name: e.target.value })}
                  />
                </label>
                <label className="field full">
                  <span>Corporate Email Address *</span>
                  <input
                    required
                    placeholder="e.g. shahbaz@finagent.pk"
                    type="email"
                    value={newUser.email}
                    onChange={(e) => setNewUser({ ...newUser, email: e.target.value })}
                  />
                </label>
                <label className="field full">
                  <span>Temporary Password *</span>
                  <input
                    required
                    minLength={8}
                    placeholder="At least 8 characters"
                    type="password"
                    value={newUser.password}
                    onChange={(e) => setNewUser({ ...newUser, password: e.target.value })}
                  />
                </label>
                <label className="field full">
                  <span>Assigned System Role (Table 18)</span>
                  <select
                    value={newUser.role}
                    onChange={(e) =>
                      setNewUser({ ...newUser, role: e.target.value as SystemUser['role'] })
                    }
                  >
                    <option value="Finance Officer">Finance Officer (Operational Invoices & Matching)</option>
                    <option value="Auditor">Auditor (Read-Only Audit Trail & Hash Verification)</option>
                    <option value="Administrator">Administrator (Configuration & User Provisioning)</option>
                  </select>
                </label>
              </div>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 20 }}>
                <AdminButton onClick={() => { setShowAddModal(false); setModalError(''); }}>Cancel</AdminButton>
                <AdminButton kind="primary" type="submit">
                  Create User
                </AdminButton>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};

export default UserManagementPage;