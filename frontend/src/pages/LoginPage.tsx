import { useState, type FormEvent } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import logo from '@brand/logo_full_color.png';
import { ApiError } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import { isSafeAppPath } from '../routes/safePath';

function safeRedirect(from: unknown): string {
  // Only allow in-app paths (no '//' or '/\' prefixes) so the redirect cannot leave the site.
  if (isSafeAppPath(from) && !/^\/(login|sign-in)(?:[?#]|$)/.test(from)) {
    return from;
  }
  return '/courses/new';
}

export default function LoginPage() {
  const { signIn, completeMfa, isAuthenticated } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const target = safeRedirect(
    new URLSearchParams(location.search).get('next') ?? (location.state as { from?: unknown } | null)?.from,
  );

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [challengeId, setChallengeId] = useState<string | null>(null);
  const [code, setCode] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  if (isAuthenticated) return <Navigate to={target} replace />;

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (challengeId ? !code.trim() : !email.trim() || !password) {
      setError(challengeId ? 'Enter your authentication code.' : 'Enter your email and password.');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const result = challengeId ? await completeMfa(challengeId, code.trim()) : await signIn(email.trim(), password);
      if (result.status === 'mfa_required') {
        setChallengeId(result.challengeId);
        setPassword('');
      } else {
        navigate(result.status === 'mfa_enrolment_required' ? '/mfa/enrol' : target, { replace: true });
      }
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 401
          ? challengeId
            ? 'That code is not valid.'
            : 'Email or password is incorrect.'
          : err instanceof Error
            ? err.message
            : 'Sign-in failed.',
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-brand-surface px-4">
      <div className="w-full max-w-sm rounded-lg bg-white p-8 shadow">
        <img src={logo} alt="Desert Diamond" className="mx-auto mb-6 h-12 w-auto" />
        <h1 className="mb-6 text-center font-heading text-2xl font-semibold text-brand-navy">Sign in to DDI-Ai</h1>
        <form onSubmit={onSubmit} noValidate className="space-y-4">
          {challengeId ? (
            <div>
              <label htmlFor="login-mfa-code" className="mb-1 block text-sm font-medium text-slate-800">
                Authentication code or recovery code
              </label>
              <input
                id="login-mfa-code"
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                required
                value={code}
                onChange={(e) => setCode(e.target.value)}
                className="w-full rounded border border-slate-300 px-3 py-2 focus:border-brand-navy focus:outline-none focus:ring-2 focus:ring-brand-gold"
              />
            </div>
          ) : (
          <>
          <div>
            <label htmlFor="login-email" className="mb-1 block text-sm font-medium text-slate-800">
              Email
            </label>
            <input
              id="login-email"
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="w-full rounded border border-slate-300 px-3 py-2 focus:border-brand-navy focus:outline-none focus:ring-2 focus:ring-brand-gold"
            />
          </div>
          <div>
            <label htmlFor="login-password" className="mb-1 block text-sm font-medium text-slate-800">
              Password
            </label>
            <input
              id="login-password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded border border-slate-300 px-3 py-2 focus:border-brand-navy focus:outline-none focus:ring-2 focus:ring-brand-gold"
            />
          </div>
          </>
          )}
          {error && (
            <p role="alert" className="text-sm text-red-700">
              {error}
            </p>
          )}
          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded bg-brand-navy px-4 py-2 font-medium text-white hover:bg-brand-navy/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold disabled:opacity-60"
          >
            {submitting ? 'Signing in…' : 'Sign in'}
          </button>
        </form>
      </div>
    </main>
  );
}
