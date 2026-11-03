import { useState, type FormEvent } from 'react';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import ReauthDialog from '../privacy/ReauthDialog';
import {
  REVOKE_ALL_CONFIRM,
  ROTATE_KEY_CONFIRM,
  adminErrorMessage,
  isAdminReauthRequired,
  revokeAllSessions,
  rotateJwtKey,
} from './adminApi';

/**
 * Admin_Console emergency actions (Req 23.2, 23.7; ddi_ai/api/routers/admin.py).
 *
 * Each action needs the confirmation phrase typed exactly. The server also needs a
 * re-authentication (password + MFA) from the last 5 minutes: on 403
 * `reauth_required` the ReauthDialog opens, and after it succeeds the action is
 * retried once.
 */

const REAUTH_AGAIN = 'The re-authentication was not accepted for this action. Try again.';
const NOT_RECORDED = ' The audit entry could not be written; Admins have been alerted.';

interface ActionProps {
  id: string;
  title: string;
  description: string;
  phrase: string;
  button: string;
  run: () => Promise<string>;
}

function EmergencyAction({ id, title, description, phrase, button, run }: ActionProps) {
  const [typed, setTyped] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reauthOpen, setReauthOpen] = useState(false);

  async function attempt(afterReauth: boolean) {
    setBusy(true);
    setError(null);
    try {
      const message = await run();
      setTyped('');
      setDone(message);
    } catch (err) {
      if (isAdminReauthRequired(err) && !afterReauth) setReauthOpen(true);
      else setError(isAdminReauthRequired(err) ? REAUTH_AGAIN : adminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    setDone(null);
    if (typed.trim() !== phrase) {
      setFieldError(`Type ${phrase} to confirm.`);
      return;
    }
    setFieldError(null);
    void attempt(false);
  }

  const inputId = `${id}-confirm`;
  const describedBy = [`${inputId}-hint`, fieldError ? `${inputId}-error` : ''].filter(Boolean).join(' ');
  return (
    <>
      <form onSubmit={onSubmit} className="card space-y-3" aria-label={title} noValidate>
        <h2 className="section-title">{title}</h2>
        <p className="text-sm text-slate-800">{description}</p>
        <div>
          <label htmlFor={inputId} className="field-label">
            Confirmation
          </label>
          <input
            id={inputId}
            type="text"
            autoComplete="off"
            spellCheck={false}
            maxLength={100}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            aria-invalid={fieldError ? true : undefined}
            aria-describedby={describedBy}
            className="field-input sm:max-w-md"
          />
          <p id={`${inputId}-hint`} className="field-hint">
            Type {phrase} exactly.
          </p>
          {fieldError && (
            <p id={`${inputId}-error`} className="field-error">
              {fieldError}
            </p>
          )}
        </div>
        <button type="submit" className="btn-danger" disabled={busy}>
          {busy ? 'Working…' : button}
        </button>
        {error && (
          <div role="alert">
            <SafeText as="p" className="text-sm text-red-700" text={error} />
          </div>
        )}
        <p role="status" className="text-sm text-slate-800">
          <SafeText text={done ?? ''} />
        </p>
      </form>
      {/* Outside the form: the dialog has its own form. */}
      <ReauthDialog
        open={reauthOpen}
        onClose={() => setReauthOpen(false)}
        onSuccess={() => {
          setReauthOpen(false);
          void attempt(true);
        }}
      />
    </>
  );
}

export default function EmergencyPage() {
  return (
    <section aria-labelledby="admin-emergency-heading">
      <PageHero
        headingId="admin-emergency-heading"
        eyebrow="Admin_Console"
        title="Emergency actions"
        lead="Use these only during a security incident. Each one needs your password and MFA code again."
      />
      <div className="space-y-6">
        <EmergencyAction
          id="admin-revoke-all"
          title="Revoke all Sessions"
          description="Signs out every user on the platform, you included. Everyone must sign in again."
          phrase={REVOKE_ALL_CONFIRM}
          button="Revoke all Sessions"
          run={async () => {
            const r = await revokeAllSessions();
            return `${r.sessions_revoked} Sessions revoked, including yours. Sign in again to continue.${r.recorded ? '' : NOT_RECORDED}`;
          }}
        />
        <EmergencyAction
          id="admin-rotate-key"
          title="Rotate the token signing key"
          description="New access tokens are signed with a new key. Tokens signed with the old key stay valid only for the grace period."
          phrase={ROTATE_KEY_CONFIRM}
          button="Rotate key"
          run={async () => {
            const r = await rotateJwtKey();
            return `Signing key rotated. New key id: ${r.kid}.${r.recorded ? '' : NOT_RECORDED}`;
          }}
        />
      </div>
    </section>
  );
}
