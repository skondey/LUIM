import { useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { apiFetch } from '../../api/client';
import PageHero from '../../components/layout/PageHero';
import { accountError, Field, RecoveryCodesPanel } from './accountUi';

/**
 * Regenerate recovery codes after password + TOTP re-authentication (Req 17.5).
 * `POST /api/auth/mfa/recovery-codes` returns `{recovery_codes}`; every earlier code
 * stops working. The new codes are shown once and dropped from state afterwards.
 */
export default function RecoveryCodesPage() {
  const navigate = useNavigate();
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
      const body = await apiFetch<{ recovery_codes: string[] }>('/api/auth/mfa/recovery-codes', {
        method: 'POST',
        body: JSON.stringify({ password, code: trimmed }),
      });
      setCodes(Array.isArray(body.recovery_codes) ? body.recovery_codes : []);
    } catch (err) {
      setError(accountError(err, 'Could not create new recovery codes.'));
    } finally {
      setPassword('');
      setCode('');
      setBusy(false);
    }
  }

  function finish() {
    setCodes(null);
    navigate('/account');
  }

  return (
    <section aria-labelledby="recovery-heading">
      <PageHero
        headingId="recovery-heading"
        eyebrow="Account security"
        title="Recovery codes"
        lead="Create a new set of 10 codes. Your previous codes stop working."
      />
      {codes ? (
        <RecoveryCodesPanel codes={codes} onDone={finish} doneLabel="Done" />
      ) : (
        <form onSubmit={onSubmit} noValidate className="card space-y-5" aria-labelledby="recovery-form-title">
          <h2 id="recovery-form-title" className="section-title">
            Confirm it is you
          </h2>
          <Field id="recovery-password" label="Current password" type="password" autoComplete="current-password" value={password} onChange={setPassword} />
          <Field
            id="recovery-code"
            label="Authentication code"
            hint="A code from your authenticator app. Recovery codes are not accepted here."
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
            <button type="submit" disabled={busy} className="btn-primary">
              {busy ? 'Creating…' : 'Create new codes'}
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
