import { useEffect, useState, type ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { apiFetch } from '../api/client';
import { isSafeAppPath } from '../routes/safePath';
import { useAuth } from './AuthContext';

/**
 * Asks `GET /api/access/check?route=<pathname>` (ddi_ai/api/routers/access.py)
 * before rendering a page, and redirects when the server refuses
 * (Req 6.3, 7.5, 7.11, 17.9, 22.7). Every API call the page makes is still
 * enforced server-side; this only decides what the SPA renders.
 */

export type AccessCheck = { allow: true } | { allow: false; reason: string; redirect: string | null };

export const ACCESS_CHECK_PATH = '/api/access/check';

/** Fallback redirect per deny code, matching the server's SPA route table. */
export const REDIRECTS: Readonly<Record<string, string>> = {
  authentication_required: '/sign-in',
  email_verification_required: '/verify-pending',
  payment_required: '/pricing',
  mfa_enrolment_required: '/mfa/enrol',
  terms_acceptance_required: '/legal/accept',
};

/** Where to send the caller for a refusal, or null to show the access-denied message. */
export function redirectFor(check: Exclude<AccessCheck, { allow: true }>, from: string): string | null {
  const fallback = REDIRECTS[check.reason];
  if (!fallback) return null;
  // Prefer the server's target (it carries the plan ref for 402) when it is the expected page.
  if (check.reason === 'authentication_required') {
    return `${fallback}?next=${encodeURIComponent(from)}`;
  }
  const server = check.redirect;
  return isSafeAppPath(server) && (server === fallback || server.startsWith(`${fallback}?`)) ? server : fallback;
}

/** A refused check as the course pages see it: the reason and the server's purchase target, if any. */
export interface AccessDenial {
  reason: string;
  redirect: string | null;
}

/** Refusals that a page may render itself instead of redirecting (course pages, Req 13.6, 13.8). */
const PAGE_HANDLED_REASONS: ReadonlySet<string> = new Set(['payment_required', 'not_found']);

type Refused = Exclude<AccessCheck, { allow: true }>;

type State =
  | { kind: 'loading' }
  | { kind: 'allowed' }
  | { kind: 'refused'; check: Refused; from: string }
  | { kind: 'error' };

interface RequireAccessProps {
  children: ReactNode;
  /**
   * Renders the page's own denial for `payment_required` and `not_found` refusals instead of the
   * redirect. Other refusals still redirect or show the access message.
   */
  onDenied?: (denial: AccessDenial) => ReactNode;
}

export default function RequireAccess({ children, onDenied }: RequireAccessProps) {
  const { initializing, user } = useAuth();
  const location = useLocation();
  const { pathname } = location;
  const from = `${pathname}${location.search}${location.hash}`;
  const userId = user?.id ?? null;
  // The answer is tied to the path and user it was asked for, so a stale "allowed"
  // never renders the next page before its own check completes.
  const checkKey = `${userId ?? ''}|${pathname}`;
  const [answer, setAnswer] = useState<{ key: string; state: State }>({ key: '', state: { kind: 'loading' } });
  const state: State = answer.key === checkKey ? answer.state : { kind: 'loading' };

  useEffect(() => {
    if (initializing) return;
    let cancelled = false;
    const settle = (next: State) => {
      if (!cancelled) setAnswer({ key: checkKey, state: next });
    };
    apiFetch<AccessCheck>(`${ACCESS_CHECK_PATH}?route=${encodeURIComponent(pathname)}`)
      .then((check) => {
        if (check.allow) {
          settle({ kind: 'allowed' });
          return;
        }
        settle({ kind: 'refused', check, from });
      })
      .catch(() => settle({ kind: 'error' }));
    return () => {
      cancelled = true;
    };
    // `from` is derived from the location; re-check only when the path or the user changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initializing, checkKey]);

  if (initializing || state.kind === 'loading') {
    return (
      <p role="status" className="py-8 text-center text-slate-600">
        Checking access…
      </p>
    );
  }
  if (state.kind === 'refused') {
    const { check } = state;
    if (onDenied && PAGE_HANDLED_REASONS.has(check.reason)) {
      return <>{onDenied({ reason: check.reason, redirect: check.redirect })}</>;
    }
    const to = redirectFor(check, state.from);
    if (to) return <Navigate to={to} replace state={{ from: state.from }} />;
    return (
      <p role="alert" className="py-8 text-center text-slate-700">
        {check.reason === 'not_found' ? 'This page was not found.' : 'You do not have access to this page.'}
      </p>
    );
  }
  if (state.kind === 'error') {
    return (
      <p role="alert" className="py-8 text-center text-slate-700">
        Could not check access to this page. Try again in a moment.
      </p>
    );
  }
  return <>{children}</>;
}
