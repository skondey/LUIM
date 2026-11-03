import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { apiFetch, setAccessToken } from '../../api/client';
import PageHero from '../../components/layout/PageHero';
import { accountError, Field } from './accountUi';

/**
 * Turn MFA off with the current password and a TOTP code (Req 17.4).
 * `POST /api/auth/mfa/disable` answers 204 and, as a Security_Event, revokes every
 * Session and clears the cookies, so the user must sign in again.
 */
export default function MfaDisablePage() {
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const trimmed = code.replace(/\s+/g, '');
    if (!password || !trimmed) {
      setError('Enter your current password and a code from your authenticator app.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await apiFetch<null>('/api/auth/mfa/disable', {
        method: 'POST',
        body: JSON.stringify({ password, code: trimmed }),
      });
      setAccessToken(null);
      setDone(true);
    } catch (err) {
      setError(accountError(err, 'Could not turn off two-factor authentication.'));
    } finally {
      setPassword('');
      setCode('');
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="mfa-disable-heading">
      <PageHero
        headingId="mfa-disable-heading"
        eyebrow="Account security"
        title="Turn off two-factor authentication"
        lead="Sign-in will need only your password. Every device is signed out."
      />
      {done ? (
        <div className="card space-y-4">
          <p role="status" className="text-sm font-medium text-brand-navy">
            Two-factor authentication is off. All your sessions were signed out.
          </p>
          {/* Full load so the app drops the revoked Session. */}
          <a href="/sign-in" className="btn-primary">
            Sign in again
          </a>
        </div>
      ) : (
        <form onSubmit={onSubmit} noValidate className="card space-y-5" aria-labelledby="mfa-disable-title">
          <h2 id="mfa-disable-title" className="section-title">
            Confirm it is you
          </h2>
          <Field id="disable-password" label="Current password" type="password" autoComplete="current-password" value={password} onChange={setPassword} />
          <Field
            id="disable-code"
            label="Authentication code"
            autoComplete="one-time-code"
            inputMode="numeric"
            value={code}
            onChange={setCode}
          />
          {error && (
            <p role="alert" className="text-sm text-red-800">
              {error}
            </p>
          )}
          <div className="flex flex-wrap gap-3">
            <button type="submit" disabled={busy} className="btn-danger">
              {busy ? 'Turning off…' : 'Turn off two-factor authentication'}
            </button>
            <Link to="/account" className="btn-secondary">
              Cancel
            </Link>
          </div>
        </form>
      )}
    </section>
  );
}
