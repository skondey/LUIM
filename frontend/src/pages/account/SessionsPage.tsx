import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiFetch, setAccessToken } from '../../api/client';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import { accountError } from './accountUi';

/**
 * The caller's live Sessions (Req 18.7, 18.8; ddi_ai/api/routers/me.py).
 *
 * `GET /api/me/sessions` lists device, approximate location (city at most), times and
 * a `current` marker; no IP address is returned. `DELETE /api/me/sessions/{id}` revokes
 * one. "Sign out other devices" revokes every non-current Session one by one. Device
 * and location strings come from request headers, so they render through SafeText.
 */

export interface SessionInfo {
  id: string;
  device: string | null;
  approx_location: string | null;
  created_at: string;
  last_used_at: string;
  current: boolean;
}

export const SESSIONS_PATH = '/api/me/sessions';

export function formatTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

type Load = { kind: 'loading' } | { kind: 'error'; message: string } | { kind: 'ready' };

export default function SessionsPage() {
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [signedOut, setSignedOut] = useState(false);

  const refresh = useCallback(async (signal?: { cancelled: boolean }) => {
    setLoad({ kind: 'loading' });
    try {
      const body = await apiFetch<{ sessions: SessionInfo[] }>(SESSIONS_PATH);
      if (signal?.cancelled) return;
      setSessions(Array.isArray(body?.sessions) ? body.sessions : []);
      setLoad({ kind: 'ready' });
    } catch (err) {
      if (!signal?.cancelled) setLoad({ kind: 'error', message: accountError(err, 'Could not load your sessions.') });
    }
  }, []);

  useEffect(() => {
    const signal = { cancelled: false };
    void refresh(signal);
    return () => {
      signal.cancelled = true;
    };
  }, [refresh]);

  const mark = (id: string, on: boolean) =>
    setPending((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  /** Revoke one Session; a 404 means it is already gone, so it is removed too. Returns success. */
  async function revokeOne(session: SessionInfo): Promise<boolean> {
    mark(session.id, true);
    try {
      await apiFetch<null>(`${SESSIONS_PATH}/${encodeURIComponent(session.id)}`, { method: 'DELETE' });
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 404)) {
        mark(session.id, false);
        throw err;
      }
    }
    mark(session.id, false);
    setSessions((prev) => prev.filter((s) => s.id !== session.id));
    return true;
  }

  async function onRevoke(session: SessionInfo) {
    setError(null);
    setNotice('');
    try {
      await revokeOne(session);
      if (session.current) {
        setAccessToken(null);
        setSignedOut(true);
      } else {
        setNotice('Session signed out.');
      }
    } catch (err) {
      setError(accountError(err, 'Could not sign out that session.'));
    }
  }

  async function onRevokeOthers() {
    setError(null);
    setNotice('');
    const others = sessions.filter((s) => !s.current);
    let failed = 0;
    for (const s of others) {
      try {
        await revokeOne(s);
      } catch {
        failed += 1;
      }
    }
    if (failed) setError(`Could not sign out ${failed} session${failed === 1 ? '' : 's'}. Try again.`);
    else setNotice('All other sessions were signed out.');
  }

  if (signedOut) {
    return (
      <section aria-labelledby="sessions-heading">
        <PageHero headingId="sessions-heading" eyebrow="Account security" title="Signed out" />
        <div className="card space-y-4">
          <p role="status" className="text-sm font-medium text-brand-navy">
            This device was signed out.
          </p>
          <a href="/sign-in" className="btn-primary">
            Sign in again
          </a>
        </div>
      </section>
    );
  }

  const hasOthers = sessions.some((s) => !s.current);

  return (
    <section aria-labelledby="sessions-heading">
      <PageHero
        headingId="sessions-heading"
        eyebrow="Account security"
        title="Where you are signed in"
        lead="Sign out any device you do not recognise."
        actions={
          hasOthers ? (
            <button type="button" onClick={onRevokeOthers} disabled={pending.size > 0} className="btn-accent">
              Sign out other devices
            </button>
          ) : undefined
        }
      />

      {error && (
        <p role="alert" className="mb-4 text-sm text-red-800">
          {error}
        </p>
      )}
      <p role="status" className="mb-4 text-sm font-medium text-brand-navy">
        {notice}
      </p>

      {load.kind === 'loading' && sessions.length === 0 && <p className="text-slate-600">Loading sessions…</p>}
      {load.kind === 'error' && (
        <div className="card space-y-3">
          <p role="alert" className="text-sm text-red-800">
            {load.message}
          </p>
          <button type="button" onClick={() => void refresh()} className="btn-secondary">
            Try again
          </button>
        </div>
      )}
      {load.kind === 'ready' && sessions.length === 0 && <p className="text-slate-600">No active sessions.</p>}

      {sessions.length > 0 && (
        <ul aria-label="Sessions" className="space-y-3">
          {sessions.map((s) => (
            <li key={s.id} className="card flex flex-wrap items-center justify-between gap-4">
              <div className="min-w-0 space-y-1">
                <p className="flex flex-wrap items-center gap-2 font-semibold text-brand-ink">
                  <SafeText text={s.device || 'Unknown device'} />
                  {s.current && <span className="badge-gold">This device</span>}
                </p>
                <p className="text-sm text-slate-600">
                  <SafeText text={s.approx_location || 'Location unknown'} />
                </p>
                <p className="text-sm text-slate-600">
                  Last used <time dateTime={s.last_used_at}>{formatTime(s.last_used_at)}</time>
                </p>
              </div>
              <button
                type="button"
                onClick={() => void onRevoke(s)}
                disabled={pending.has(s.id)}
                className={s.current ? 'btn-secondary' : 'btn-danger'}
                aria-label={s.current ? 'Sign out this device' : `Sign out ${s.device || 'unknown device'}`}
              >
                {pending.has(s.id) ? 'Signing out…' : s.current ? 'Sign out this device' : 'Sign out'}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
