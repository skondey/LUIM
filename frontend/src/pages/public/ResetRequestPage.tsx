import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { apiFetch } from '../../api/client';
import { AuthShell, BUTTON_CLASS, FormAlert, FormStatus, LINK_CLASS, TextField, errorMessage } from './authUi';

export const RESET_REQUEST_PATH = '/api/auth/password-reset';

/** Ask for a password reset link (Req 6.4, 6.6). The answer is the same for any address. */
export default function ResetRequestPage() {
  const [email, setEmail] = useState('');
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!email.trim()) {
      setError('Enter your email address.');
      return;
    }
    setSubmitting(true);
    setError(null);
    setSent(false);
    try {
      await apiFetch(RESET_REQUEST_PATH, { method: 'POST', body: JSON.stringify({ email: email.trim() }), skipAuth: true });
      setSent(true);
    } catch (err) {
      setError(errorMessage(err, 'Could not send a reset link. Try again.'));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthShell title="Reset your password">
      <form onSubmit={onSubmit} noValidate className="space-y-4">
        <TextField
          id="reset-request-email"
          label="Email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={setEmail}
        />
        <FormAlert message={error} />
        {sent && <FormStatus>If an account uses this address, a reset link is on its way.</FormStatus>}
        <button type="submit" disabled={submitting} className={BUTTON_CLASS}>
          {submitting ? 'Sending…' : 'Send reset link'}
        </button>
      </form>
      <p className="mt-6 text-center text-sm text-slate-700">
        <Link to="/sign-in" className={LINK_CLASS}>
          Back to sign in
        </Link>
      </p>
    </AuthShell>
  );
}
