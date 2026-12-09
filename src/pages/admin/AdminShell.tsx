// src/pages/admin/AdminShell.tsx
import React, { useState, useEffect, useRef } from 'react';
import { useLocation, useNavigate, Outlet } from 'react-router-dom';
import { AdminIcon, AdminIconName } from './AdminIcons';
import { api } from '../../utils/api';
import systemLogo from '../../assets/images/finagent_system_logo.jpg';
import { clearSession } from '../../utils/api';

interface NavItem {
  to: string;
  label: string;
  icon: AdminIconName;
}

interface NavGroup {
  label: string;
  items: NavItem[];
}

const NAV_GROUPS: NavGroup[] = [
  {
    label: 'Administration',
    items: [
      { to: '/admin/overview', label: 'Admin Overview', icon: 'overview' },
      { to: '/admin/users', label: 'User Management', icon: 'users' },
      { to: '/admin/vendors', label: 'Vendor & Blacklist', icon: 'shield' },
      { to: '/admin/vendor-templates', label: 'Vendor Templates', icon: 'policy' },
      { to: '/admin/requests', label: 'Pending Requests', icon: 'users' },
    ],
  },
  {
    label: 'System Configuration',
    items: [
      { to: '/admin/policies-ai', label: 'Thresholds & Policies', icon: 'policy' },
      { to: '/admin/tax-kb', label: 'Tax Knowledge Base', icon: 'tax' },
      { to: '/admin/monitoring-audit', label: 'Monitoring & Audit', icon: 'monitor' },
      { to: '/admin/emails', label: 'Email Log', icon: 'mail' },
      { to: '/admin/deadlines', label: 'Statutory Deadlines', icon: 'calendar' },
    ],
  },
];

const ROUTE_TITLES: Record<string, string> = {
  '/admin/overview': 'Admin Overview',
  '/admin/users': 'User Management & Permissions',
  '/admin/vendors': 'Vendor & Blacklist Management',
  '/admin/vendor-templates': 'Vendor Invoice Templates',
  '/admin/policies-ai': 'Thresholds & AI Policies',
  '/admin/tax-kb': 'Tax Knowledge Base (FBR & PRA)',
  '/admin/monitoring-audit': 'Monitoring, Stuck Tasks & Audit Trail',
  '/admin/deadlines': 'Statutory Filing Deadlines & Alerts',
  '/admin/requests': 'Pending Registration Approvals',
  '/admin/emails': 'Email Log',
};

export interface AdminShellProps {
  children?: React.ReactNode;
  activePath?: string;
  onNavigate?: (path: string) => void;
}

export const AdminShell: React.FC<AdminShellProps> = ({
  children,
  activePath: propActivePath,
  onNavigate: propOnNavigate,
}) => {
  const location = useLocation();
  const navigate = useNavigate();
  const currentPath = propActivePath || location.pathname;

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [me, setMe] = useState<{ name: string; email: string } | null>(null);
  const [pendingCount, setPendingCount] = useState(0);
  const [failedMailCount, setFailedMailCount] = useState(0);

  const profileRef = useRef<HTMLDivElement>(null);
  const notificationsRef = useRef<HTMLDivElement>(null);

  // Real account details and real alert counts (refreshed on every page change)
  useEffect(() => {
    api('/auth/me').then((u) => setMe({ name: u.name, email: u.email })).catch(() => { });
  }, []);
  useEffect(() => {
    api<unknown[]>('/admin/registrations?status=pending').then((r) => setPendingCount(r.length)).catch(() => { });
    api<unknown[]>('/admin/emails?status=failed&limit=50').then((r) => setFailedMailCount(r.length)).catch(() => { });
  }, [currentPath]);
  const alertCount = pendingCount + failedMailCount;
  const displayName = me?.name ?? 'Administrator';
  const initials = displayName.split(/\s+/).map((w) => w[0]).join('').slice(0, 2).toUpperCase();

  // Close menus & scroll to top on path change
  useEffect(() => {
    setDrawerOpen(false);
    setProfileOpen(false);
    setNotificationsOpen(false);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, [currentPath]);

  // Click outside listener for dropdowns
  useEffect(() => {
    const handleOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node;
      if (profileRef.current && !profileRef.current.contains(target)) {
        setProfileOpen(false);
      }
      if (notificationsRef.current && !notificationsRef.current.contains(target)) {
        setNotificationsOpen(false);
      }
    };
    window.addEventListener('mousedown', handleOutsideClick);
    return () => window.removeEventListener('mousedown', handleOutsideClick);
  }, []);

  const handleNavClick = (to: string, e: React.MouseEvent) => {
    e.preventDefault();
    if (propOnNavigate) {
      propOnNavigate(to);
    } else {
      navigate(to);
    }
    setDrawerOpen(false);
  };

  const currentTitle = ROUTE_TITLES[currentPath] ?? 'Admin Console';

  return (
    <div className="admin-shell">
      {/* Mobile drawer scrim */}
      <button
        aria-label="Close navigation"
        className={`drawer-scrim ${drawerOpen ? 'visible' : ''}`}
        onClick={() => setDrawerOpen(false)}
        type="button"
      />

      {/* Persistent Sidebar */}
      <aside className={`sidebar ${drawerOpen ? 'drawer-open' : ''}`}>
        {/* Brand */}
        <a href="/" className="brand" style={{ textDecoration: 'none' }} title="Return to Landing Page">
          <img
            src={systemLogo}
            alt="FinAgent Logo"
            style={{ width: '38px', height: '38px', objectFit: 'contain', borderRadius: '6px' }}
          />
          <div>
            <strong>
              <span>Fin</span>Agent
            </strong>
            <small>Pakistan SME Finance AI</small>
          </div>
        </a>

        {/* Workspace */}
        <div className="workspace">
          <span>FA</span>
          <div>
            <small>Enterprise SME</small>
            <strong>Punjab (PRA) Scope</strong>
          </div>
        </div>

        {/* Navigation Groups */}
        <nav aria-label="Administrator navigation">
          {NAV_GROUPS.map((group) => (
            <div className="nav-group" key={group.label}>
              <p>{group.label}</p>
              {group.items.map((item) => {
                const isActive = currentPath === item.to;
                return (
                  <a
                    key={item.to}
                    className={`nav-item ${isActive ? 'active' : ''}`}
                    href={item.to}
                    onClick={(e) => handleNavClick(item.to, e)}
                  >
                    <AdminIcon name={item.icon} />
                    <span>{item.label}</span>
                  </a>
                );
              })}
            </div>
          ))}
        </nav>

        {/* Sidebar Administrator Profile */}
        <div className="sidebar-profile">
          <span className="avatar">{initials}</span>
          <div>
            <strong>{displayName}</strong>
            <small>{me?.email ?? ''}</small>
          </div>
        </div>
      </aside>

      {/* Main Application Area */}
      <div className="app-main">
        {/* Sticky Topbar */}
        <header className="topbar">
          <button
            aria-label="Open navigation"
            className="mobile-menu"
            onClick={() => setDrawerOpen(true)}
            type="button"
          >
            <AdminIcon name="menu" />
          </button>

          <div className="breadcrumb">
            <span>Administration</span>
            <strong>{currentTitle}</strong>
          </div>

          <div className="topbar-actions">
            {/* Notification Popover */}

            {/* Notification Popover */}
            <div className="popover-wrap" ref={notificationsRef}>
              <button
                aria-label="Notifications"
                className="icon-button"
                onClick={() => {
                  setNotificationsOpen(!notificationsOpen);
                  setProfileOpen(false);
                }}
                type="button"
              >
                <AdminIcon name="bell" />
                {alertCount > 0 && <em>{alertCount}</em>}
              </button>

              {notificationsOpen && (
                <div className="popover notification-popover">
                  <strong>Administrator Alerts</strong>
                  {alertCount === 0 && <p>No new alerts.</p>}
                  {pendingCount > 0 && (
                    <p>
                      <b>{pendingCount} registration{pendingCount > 1 ? 's' : ''}</b> waiting for approval.{' '}
                      <a href="/admin/requests">Review</a>
                    </p>
                  )}
                  {failedMailCount > 0 && (
                    <p>
                      <b style={{ color: 'var(--red)' }}>{failedMailCount} email{failedMailCount > 1 ? 's' : ''} failed</b> to send.{' '}
                      <a href="/admin/emails">View</a>
                    </p>
                  )}
                </div>
              )}
            </div>

            {/* Administrator Profile Menu */}
            <div className="profile-wrap" ref={profileRef}>
              <button
                className="profile-button"
                onClick={() => {
                  setProfileOpen(!profileOpen);
                  setNotificationsOpen(false);
                }}
                type="button"
              >
                <span className="avatar">{initials}</span>
                <span>
                  <strong>{displayName}</strong>
                  <small>{me?.email ?? ''}</small>
                </span>
                <AdminIcon name="chevron" size={15} />
              </button>

              {profileOpen && (
                <div className="popover profile-menu">
                  <button onClick={() => navigate('/admin/users')} type="button">
                    <AdminIcon name="users" size={15} />
                    <span>Manage User Accounts</span>
                  </button>
                  <button onClick={() => navigate('/admin/policies-ai')} type="button">
                    <AdminIcon name="policy" size={15} />
                    <span>System Settings & Thresholds</span>
                  </button>
                  <button
                    onClick={() => {
                      clearSession();
                      navigate('/login', { replace: true });
                    }}
                    type="button"
                  >
                    <AdminIcon name="logout" size={15} />
                    <span>Sign Out</span>
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        {/* Page Content */}
        <main className="page-frame">
          {children || <Outlet />}
        </main>
      </div>
    </div>
  );
};

export default AdminShell;
