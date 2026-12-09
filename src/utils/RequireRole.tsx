import { useEffect, useState, type ReactNode } from 'react';
import { Navigate } from 'react-router';
import { api, ApiError, clearSession } from './api';

export type Role = 'administrator' | 'finance_officer' | 'auditor';

// Where each role lands after login (same targets LoginPage uses).
export const HOME_BY_ROLE: Record<Role, string> = {
  administrator: '/admin/users',
  finance_officer: '/officer/dashboard',
  auditor: '/auditor/dashboard',
};

type Check =
  | { status: 'checking' }
  | { status: 'ok'; role: Role }
  | { status: 'login' }
  | { status: 'offline' };

/**
 * Route guard. Renders `children` only for a signed-in user whose role is in `roles`.
 *  - no token                    -> /login
 *  - token rejected by backend   -> session cleared, /login
 *  - signed in with another role -> that role's own home page
 * The role is taken from GET /auth/me (the server), not from localStorage, so editing
 * localStorage in dev tools cannot open another role's screens. The backend still enforces
 * permissions on every API call; this guard only stops the pages from opening.
 */
export default function RequireRole({ roles, children }: { roles: Role[]; children: ReactNode }) {
  const hasToken = !!localStorage.getItem('finagent_token');
  const [check, setCheck] = useState<Check>({ status: hasToken ? 'checking' : 'login' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!hasToken) return;
    let cancelled = false;
    setCheck({ status: 'checking' });
    api<{ role: Role }>('/auth/me')
      .then((me) => {
        if (cancelled) return;
        localStorage.setItem('finagent_role', me.role);
        setCheck({ status: 'ok', role: me.role });
      })
      .catch((e) => {
        if (cancelled) return;
        if (e instanceof ApiError && e.status === 0) {
          setCheck({ status: 'offline' });
        } else {
          clearSession();
          setCheck({ status: 'login' });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [hasToken, attempt]);

  if (check.status === 'login') return <Navigate to="/login" replace />;

  if (check.status === 'checking') {
    return (
      <div className="min-h-screen flex items-center justify-center text-sm text-slate-500">
        Checking your session...
      </div>
    );
  }

  if (check.status === 'offline') {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center gap-3 text-sm text-slate-600">
        <p>Cannot reach the backend. Is the server running?</p>
        <button
          type="button"
          onClick={() => setAttempt((n) => n + 1)}
          className="px-4 py-2 rounded-lg bg-[#0B2546] text-white cursor-pointer"
        >
          Try again
        </button>
      </div>
    );
  }

  if (!roles.includes(check.role)) {
    return <Navigate to={HOME_BY_ROLE[check.role] ?? '/login'} replace />;
  }
  return <>{children}</>;
}
