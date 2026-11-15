import { useState, type FormEvent } from 'react';
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { signInHeading } from '../../branding/strings';
import { usePublicProductName } from '../../components/PublicHeader';
import { useAuth } from '../../auth/AuthContext';
import { isSafeAppPath } from '../../routes/safePath';
import { AuthShell, BUTTON_CLASS, FormAlert, LINK_CLASS, TextField, errorMessage } from './authUi';

const DEFAULT_TARGET = '/courses/new';

/** `?next=` (or router state `from`) when it is a same-app path other than the sign-in pages. */
function redirectTarget(next: unknown): string {
  if (isSafeAppPath(next) && !/^\/(login|sign-in)(?:[?#/]|$)/.test(next)) return next;
  return DEFAULT_TARGET;
}

export default function SignInPage() {
  const { signIn, completeMfa, isAuthenticated } = useAuth();
  const productName = usePublicProductName();
  const navigate = useNavigate();
  const location = useLocation();
  const target = redirectTarget(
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
      if (!challengeId) setPassword('');
      setError(
        err instanceof ApiError && err.status === 401
          ? challengeId
            ? 'That code is not valid.'
            : 'Email or password is incorrect.'
          : errorMessage(err, 'Sign-in failed.'),
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthShell title={signInHeading(productName)}>
      <form onSubmit={onSubmit} noValidate className="space-y-4">
        {challengeId ? (
          <TextField
            id="sign-in-mfa-code"
            label="Authentication code or recovery code"
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            required
            value={code}
            onChange={setCode}
          />
        ) : (
          <>
            <TextField
              id="sign-in-email"
              label="Email"
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={setEmail}
            />
            <TextField
              id="sign-in-password"
              label="Password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={setPassword}
            />
          </>
        )}
        <FormAlert message={error} />
        <button type="submit" disabled={submitting} className={BUTTON_CLASS}>
          {submitting ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
      {!challengeId && (
        <div className="mt-6 space-y-2 text-center text-sm text-fg">
          <p>
            <Link to="/reset" className={LINK_CLASS}>
              Forgot your password?
            </Link>
          </p>
          <p>
            No account yet?{' '}
            <Link to="/sign-up" className={LINK_CLASS}>
              Create one
            </Link>
          </p>
        </div>
      )}
    </AuthShell>
  );
}
