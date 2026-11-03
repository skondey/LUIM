import { useState, type FormEvent } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { apiFetch } from '../../api/client';
import { useAuth } from '../../auth/AuthContext';
import { AuthShell, BUTTON_CLASS, FormAlert, FormStatus, LINK_CLASS, TextField, errorMessage } from './authUi';

export const RESEND_PATH = '/api/auth/verify/resend';

/** "Check your email" with a resend button (Req 6.3, 6.6). The answer is the same for any address. */
export default function VerifyPendingPage() {
  const { user } = useAuth();
  const location = useLocation();
  const stateEmail = (location.state as { email?: unknown } | null)?.email;
  const [email, setEmail] = useState(user?.email ?? (typeof stateEmail === 'string' ? stateEmail : ''));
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
      await apiFetch(RESEND_PATH, { method: 'POST', body: JSON.stringify({ email: email.trim() }), skipAuth: true });
      setSent(true);
    } catch (err) {
      setError(errorMessage(err, 'Could not send a new link. Try again.'));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthShell title="Check your email">
      <p className="mb-4 text-sm text-slate-800">
        We sent a verification link to your email address. Open it to finish setting up your account.
      </p>
      <form onSubmit={onSubmit} noValidate className="space-y-4">
        <TextField
          id="verify-pending-email"
          label="Email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={setEmail}
        />
        <FormAlert message={error} />
        {sent && <FormStatus>If this address still needs verifying, a new link is on its way.</FormStatus>}
        <button type="submit" disabled={submitting} className={BUTTON_CLASS}>
          {submitting ? 'Sending…' : 'Resend verification email'}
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
