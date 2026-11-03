import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ApiError, apiFetch } from '../../api/client';
import { AuthShell, FormAlert, FormStatus, LINK_CLASS, errorMessage } from './authUi';

export const VERIFY_PATH = '/api/auth/verify';

type State = 'working' | 'verified' | 'invalid' | 'error';

/** Target of the emailed `/verify?token=` link (Req 6.7, 6.8). Every bad link gets the same message. */
export default function VerifyPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const [token] = useState(() => new URLSearchParams(location.search).get('token') ?? '');
  const [state, setState] = useState<State>(token ? 'working' : 'invalid');
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    if (!token || started.current) return;
    started.current = true;
    // Drop the token from the address bar and history.
    navigate(location.pathname, { replace: true });
    apiFetch(VERIFY_PATH, { method: 'POST', body: JSON.stringify({ token }), skipAuth: true })
      .then(() => setState('verified'))
      .catch((err) => {
        if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
          setState('invalid');
        } else {
          setError(errorMessage(err, 'Could not verify your email. Try again.'));
          setState('error');
        }
      });
  }, [token, navigate, location.pathname]);

  return (
    <AuthShell title="Verify your email">
      {state === 'working' && <FormStatus>Verifying your email…</FormStatus>}
      {state === 'verified' && (
        <>
          <FormStatus>Your email address is verified.</FormStatus>
          <p className="mt-6 text-center text-sm">
            <Link to="/sign-in" className={LINK_CLASS}>
              Continue to sign in
            </Link>
          </p>
        </>
      )}
      {state === 'invalid' && (
        <>
          <FormAlert message="This verification link is invalid or has expired." />
          <p className="mt-6 text-center text-sm">
            <Link to="/verify-pending" className={LINK_CLASS}>
              Request a new link
            </Link>
          </p>
        </>
      )}
      {state === 'error' && <FormAlert message={error} />}
    </AuthShell>
  );
}
