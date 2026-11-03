import { useState, type FormEvent } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ApiError, apiFetch } from '../../api/client';
import { AuthShell, BUTTON_CLASS, FormAlert, FormStatus, LINK_CLASS, TextField, errorMessage, fieldErrors } from './authUi';

export const RESET_COMPLETE_PATH = '/api/auth/password-reset/complete';

/** Target of the emailed `/reset?token=` link: set a new password (Req 6.7, 6.9). */
export default function ResetPage() {
  const location = useLocation();
  const [token] = useState(() => new URLSearchParams(location.search).get('token') ?? '');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [linkInvalid, setLinkInvalid] = useState(!token);
  const [done, setDone] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setErrors({});
    setError(null);
    if (password !== confirm) {
      setErrors({ confirm: 'The passwords do not match.' });
      setConfirm('');
      return;
    }
    setSubmitting(true);
    try {
      await apiFetch(RESET_COMPLETE_PATH, { method: 'POST', body: JSON.stringify({ token, password }), skipAuth: true });
      setDone(true);
    } catch (err) {
      setPassword('');
      setConfirm('');
      const perField = fieldErrors(err);
      if (perField.password) setErrors({ password: perField.password });
      else if (perField.token || (err instanceof ApiError && err.status === 400)) setLinkInvalid(true);
      else setError(errorMessage(err, 'Could not reset your password. Try again.'));
    } finally {
      setSubmitting(false);
    }
  }

  if (done) {
    return (
      <AuthShell title="Password changed">
        <FormStatus>Your password is changed and every session was signed out.</FormStatus>
        <p className="mt-6 text-center text-sm">
          <Link to="/sign-in" className={LINK_CLASS}>
            Sign in
          </Link>
        </p>
      </AuthShell>
    );
  }

  if (linkInvalid) {
    return (
      <AuthShell title="Reset your password">
        <FormAlert message="This reset link is invalid or has expired." />
        <p className="mt-6 text-center text-sm">
          <Link to="/reset" className={LINK_CLASS}>
            Request a new link
          </Link>
        </p>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Choose a new password">
      <form onSubmit={onSubmit} noValidate className="space-y-4">
        <TextField
          id="reset-password"
          label="New password (12 to 128 characters)"
          type="password"
          autoComplete="new-password"
          required
          maxLength={128}
          value={password}
          onChange={setPassword}
          error={errors.password}
        />
        <TextField
          id="reset-password-confirm"
          label="Confirm new password"
          type="password"
          autoComplete="new-password"
          required
          maxLength={128}
          value={confirm}
          onChange={setConfirm}
          error={errors.confirm}
        />
        <FormAlert message={error} />
        <button type="submit" disabled={submitting} className={BUTTON_CLASS}>
          {submitting ? 'Saving…' : 'Set new password'}
        </button>
      </form>
    </AuthShell>
  );
}
