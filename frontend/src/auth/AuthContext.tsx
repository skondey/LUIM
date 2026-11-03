import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { apiFetch, onSessionExpired, refreshAccessToken, setAccessToken } from '../api/client';

/**
 * Session state for the SPA (Req 18.6, 18.11).
 *
 * - The refresh token lives only in the HttpOnly cookie set by the server; this
 *   module never touches sessionStorage or localStorage.
 * - The access token is kept in memory via `setAccessToken` (api/client.ts).
 * - On load the session is restored with `POST /api/auth/refresh` (cookie), then
 *   the user is loaded from `GET /api/auth/me`.
 */

export interface AuthUser {
  id: string;
  email: string;
  role: string;
}

/** Body of a successful `/api/auth/sign-in`, `/api/auth/mfa/challenge` or `/api/auth/refresh`. */
export interface SessionResponse {
  status: 'signed_in' | 'mfa_enrolment_required';
  access_token: string;
  token_type: string;
  expires_in: number;
  access_expires_at: string;
}

interface MfaRequiredResponse {
  status: 'mfa_required';
  challenge_id: string;
  expires_at: string;
}

export type SignInResult =
  | { status: 'signed_in' }
  /** Restricted Session: the account must enrol in MFA before anything else (Req 17.9). */
  | { status: 'mfa_enrolment_required' }
  | { status: 'mfa_required'; challengeId: string; expiresAt: string };

export interface AuthContextValue {
  user: AuthUser | null;
  /** Current access token (memory only). */
  token: string | null;
  isAuthenticated: boolean;
  /** True until the cookie refresh and user load on first render have finished. */
  initializing: boolean;
  signIn: (email: string, password: string) => Promise<SignInResult>;
  /** Second factor for a `mfa_required` sign-in: TOTP or a recovery code. */
  completeMfa: (challengeId: string, code: string) => Promise<SignInResult>;
  /** @deprecated alias of `signIn`. */
  login: (email: string, password: string) => Promise<SignInResult>;
  signOut: () => Promise<void>;
}

export const SIGN_IN_PATH = '/api/auth/sign-in';
export const MFA_CHALLENGE_PATH = '/api/auth/mfa/challenge';
export const SIGN_OUT_PATH = '/api/auth/sign-out';
export const CURRENT_USER_PATH = '/api/auth/me';

// ------------------------------------------------------------ sign-out event

type Listener = () => void;
const signOutListeners = new Set<Listener>();

/**
 * Subscribe to "the session ended" (explicit sign-out or a refresh that failed
 * while signed in) so other state, e.g. the Assistant conversation, can be
 * cleared. Returns an unsubscribe function.
 */
export function onSignOut(cb: Listener): () => void {
  signOutListeners.add(cb);
  return () => {
    signOutListeners.delete(cb);
  };
}

function emitSignOut(): void {
  for (const cb of [...signOutListeners]) {
    try {
      cb();
    } catch {
      // A failing listener must not stop the others.
    }
  }
}

// ------------------------------------------------------------ provider

const AuthContext = createContext<AuthContextValue | null>(null);

async function fetchCurrentUser(): Promise<AuthUser | null> {
  try {
    return await apiFetch<AuthUser>(CURRENT_USER_PATH);
  } catch {
    return null;
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [initializing, setInitializing] = useState(true);
  const signedInRef = useRef(false);

  const clearLocal = useCallback(() => {
    setAccessToken(null);
    setToken(null);
    setUser(null);
    const wasSignedIn = signedInRef.current;
    signedInRef.current = false;
    return wasSignedIn;
  }, []);

  const applyToken = useCallback(async (accessToken: string) => {
    setAccessToken(accessToken);
    setToken(accessToken);
    signedInRef.current = true;
    // A restricted mfa_enrolment Session may not be allowed to read the user; keep the token anyway.
    const me = await fetchCurrentUser();
    setUser(me);
  }, []);

  // The client clears the token when a refresh fails; mirror that here.
  useEffect(
    () =>
      onSessionExpired(() => {
        if (clearLocal()) emitSignOut();
      }),
    [clearLocal],
  );

  // Restore the session from the refresh cookie on first load.
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const restored = await refreshAccessToken();
      if (!cancelled && restored) await applyToken(restored);
      if (!cancelled) setInitializing(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [applyToken]);

  const finishSession = useCallback(
    async (body: SessionResponse): Promise<SignInResult> => {
      await applyToken(body.access_token);
      return { status: body.status === 'mfa_enrolment_required' ? 'mfa_enrolment_required' : 'signed_in' };
    },
    [applyToken],
  );

  const signIn = useCallback(
    async (email: string, password: string): Promise<SignInResult> => {
      const body = await apiFetch<SessionResponse | MfaRequiredResponse>(SIGN_IN_PATH, {
        method: 'POST',
        body: JSON.stringify({ email, password }),
        skipAuth: true,
      });
      if (body.status === 'mfa_required') {
        return { status: 'mfa_required', challengeId: body.challenge_id, expiresAt: body.expires_at };
      }
      return finishSession(body);
    },
    [finishSession],
  );

  const completeMfa = useCallback(
    async (challengeId: string, code: string): Promise<SignInResult> => {
      const body = await apiFetch<SessionResponse>(MFA_CHALLENGE_PATH, {
        method: 'POST',
        body: JSON.stringify({ challenge_id: challengeId, code }),
        skipAuth: true,
      });
      return finishSession(body);
    },
    [finishSession],
  );

  const signOut = useCallback(async () => {
    try {
      await apiFetch<null>(SIGN_OUT_PATH, { method: 'POST' });
    } catch {
      // The local session is cleared whatever the server says.
    }
    clearLocal();
    emitSignOut();
  }, [clearLocal]);

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      token,
      isAuthenticated: user !== null && token !== null,
      initializing,
      signIn,
      completeMfa,
      login: signIn,
      signOut,
    }),
    [user, token, initializing, signIn, completeMfa, signOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
  return ctx;
}
