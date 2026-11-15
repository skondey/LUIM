import { useState, type FormEvent } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { ApiError } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import { signInHeading } from '../branding/strings';
import { PublicHeader, usePublicProductName } from '../components/PublicHeader';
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
  const productName = usePublicProductName();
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
    <main className="flex min-h-screen items-center justify-center bg-panel px-4">
      <div className="w-full max-w-sm rounded-2xl border border-line bg-panel p-5 shadow-card sm:p-8">
        <PublicHeader>
          <h1 className="mb-6 text-center font-heading text-2xl font-semibold text-fg">
            {signInHeading(productName)}
          </h1>
        </PublicHeader>
        <form onSubmit={onSubmit} noValidate className="space-y-4">
          {challengeId ? (
            <div>
              <label htmlFor="login-mfa-code" className="mb-1 block text-sm font-medium text-fg">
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
                className="w-full rounded border border-line px-3 py-2 focus:border-focus focus:outline-none focus:ring-2 focus:ring-focus"
              />
            </div>
          ) : (
          <>
          <div>
            <label htmlFor="login-email" className="mb-1 block text-sm font-medium text-fg">
              Email
            </label>
            <input
              id="login-email"
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="w-full rounded border border-line px-3 py-2 focus:border-focus focus:outline-none focus:ring-2 focus:ring-focus"
            />
          </div>
          <div>
            <label htmlFor="login-password" className="mb-1 block text-sm font-medium text-fg">
              Password
            </label>
            <input
              id="login-password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded border border-line px-3 py-2 focus:border-focus focus:outline-none focus:ring-2 focus:ring-focus"
            />
          </div>
          </>
          )}
          {error && (
            <p role="alert" className="text-sm text-danger">
              {error}
            </p>
          )}
          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded bg-accent px-4 py-2 font-medium text-on-accent hover:bg-accent/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus disabled:opacity-60"
          >
            {submitting ? 'Signing in…' : 'Sign in'}
          </button>
        </form>
      </div>
    </main>
  );
}
