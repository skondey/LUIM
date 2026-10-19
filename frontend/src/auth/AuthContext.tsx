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
import { apiFetch, setAuthTokenGetter, setRefreshHandler } from '../api/client';

export interface AuthUser {
  id: string;
  email: string;
  role: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  user: AuthUser;
}

export interface AuthContextValue {
  user: AuthUser | null;
  /** Current access token (memory only). */
  token: string | null;
  isAuthenticated: boolean;
  /** True while a stored refresh token is being exchanged on first load. */
  initializing: boolean;
  login: (email: string, password: string) => Promise<void>;
  signOut: () => void;
}

/** Refresh token survives reloads within the tab; access token never leaves memory. */
export const REFRESH_STORAGE_KEY = 'ddi-ai.refresh_token';

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [initializing, setInitializing] = useState<boolean>(
    () => sessionStorage.getItem(REFRESH_STORAGE_KEY) !== null,
  );
  // Ref so apiFetch sees a refreshed token immediately, before React re-renders.
  const tokenRef = useRef<string | null>(null);

  const applySession = useCallback((data: TokenResponse) => {
    tokenRef.current = data.access_token;
    sessionStorage.setItem(REFRESH_STORAGE_KEY, data.refresh_token);
    setToken(data.access_token);
    setUser(data.user);
  }, []);

  const clearSession = useCallback(() => {
    tokenRef.current = null;
    sessionStorage.removeItem(REFRESH_STORAGE_KEY);
    setToken(null);
    setUser(null);
  }, []);

  const refresh = useCallback(async (): Promise<string | null> => {
    const refreshToken = sessionStorage.getItem(REFRESH_STORAGE_KEY);
    if (!refreshToken) return null;
    try {
      const data = await apiFetch<TokenResponse>('/api/auth/refresh', {
        method: 'POST',
        body: JSON.stringify({ refresh_token: refreshToken }),
        skipAuth: true,
      });
      applySession(data);
      return data.access_token;
    } catch {
      clearSession();
      return null;
    }
  }, [applySession, clearSession]);

  useEffect(() => {
    setAuthTokenGetter(() => tokenRef.current);
    setRefreshHandler(refresh);
    return () => setRefreshHandler(null);
  }, [refresh]);

  // Restore the session from a stored refresh token on first load.
  useEffect(() => {
    if (!initializing) return;
    void refresh().finally(() => setInitializing(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const login = useCallback(
    async (email: string, password: string) => {
      const data = await apiFetch<TokenResponse>('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
        skipAuth: true,
      });
      applySession(data);
    },
    [applySession],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      token,
      isAuthenticated: user !== null && token !== null,
      initializing,
      login,
      signOut: clearSession,
    }),
    [user, token, initializing, login, clearSession],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
  return ctx;
}
