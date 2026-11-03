import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAccessToken, setAccessToken } from '../api/client';
import { AuthProvider, onSignOut, useAuth, type AuthContextValue, type SignInResult } from './AuthContext';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const USER = { id: 'u1', email: 'ada@example.com', role: 'student' };
const SESSION = {
  status: 'signed_in',
  access_token: 'tok-1',
  token_type: 'bearer',
  expires_in: 900,
  access_expires_at: '2030-01-01T00:00:00Z',
};

type Handler = (url: string, init: RequestInit) => Response;

let auth: AuthContextValue;
function Probe() {
  auth = useAuth();
  return <p data-testid="user">{auth.user?.email ?? 'none'}</p>;
}

async function mount(handler: Handler) {
  fetchMock.mockImplementation(async (url: string, init: RequestInit) => handler(url, init));
  render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  );
  await waitFor(() => expect(auth.initializing).toBe(false));
}

const fetchMock = vi.fn();
const anonymous: Handler = (url) => (url === '/api/auth/refresh' ? res(401, { error: 'authentication_required' }) : res(404));

function calls(path: string) {
  return fetchMock.mock.calls.filter(([url]) => url === path);
}

describe('AuthProvider', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    localStorage.clear();
    sessionStorage.clear();
  });

  afterEach(() => {
    setAccessToken(null);
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('restores the session from the refresh cookie and never uses Web Storage', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    await mount((url) => {
      if (url === '/api/auth/refresh') return res(200, SESSION);
      if (url === '/api/auth/me') return res(200, USER);
      if (url === '/api/auth/sign-in') return res(200, { ...SESSION, access_token: 'tok-2' });
      return res(204);
    });

    expect(screen.getByTestId('user')).toHaveTextContent(USER.email);
    expect(getAccessToken()).toBe('tok-1');
    expect(auth.isAuthenticated).toBe(true);

    await act(async () => {
      await auth.signIn(USER.email, 'correct horse battery');
    });
    await act(async () => {
      await auth.signOut();
    });

    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it('returns an MFA challenge and signs in only after completeMfa', async () => {
    await mount((url, init) => {
      if (url === '/api/auth/sign-in') {
        return res(200, { status: 'mfa_required', challenge_id: 'ch-1', expires_at: '2030-01-01T00:05:00Z' });
      }
      if (url === '/api/auth/mfa/challenge') {
        return JSON.parse(String(init.body)).code === '123456' ? res(200, SESSION) : res(401, { error: 'mfa_code_invalid' });
      }
      if (url === '/api/auth/me') return res(200, USER);
      return anonymous(url, init);
    });

    let result: SignInResult | undefined;
    await act(async () => {
      result = await auth.signIn(USER.email, 'correct horse battery');
    });
    expect(result).toEqual({ status: 'mfa_required', challengeId: 'ch-1', expiresAt: '2030-01-01T00:05:00Z' });
    expect(getAccessToken()).toBeNull();
    expect(auth.isAuthenticated).toBe(false);

    await act(async () => {
      result = await auth.completeMfa('ch-1', '123456');
    });
    expect(result).toEqual({ status: 'signed_in' });
    expect(JSON.parse(String(calls('/api/auth/mfa/challenge')[0][1].body))).toEqual({ challenge_id: 'ch-1', code: '123456' });
    expect(getAccessToken()).toBe('tok-1');
    expect(screen.getByTestId('user')).toHaveTextContent(USER.email);
  });

  it('signOut posts sign-out, clears the session and emits the sign-out event even if the call fails', async () => {
    await mount((url) => {
      if (url === '/api/auth/refresh') return res(200, SESSION);
      if (url === '/api/auth/me') return res(200, USER);
      if (url === '/api/auth/sign-out') return res(500, { error: 'internal_error' });
      return res(404);
    });
    const listener = vi.fn();
    const unsubscribe = onSignOut(listener);

    await act(async () => {
      await auth.signOut();
    });
    unsubscribe();

    expect(calls('/api/auth/sign-out')).toHaveLength(1);
    expect(listener).toHaveBeenCalledTimes(1);
    expect(getAccessToken()).toBeNull();
    expect(auth.isAuthenticated).toBe(false);
    expect(screen.getByTestId('user')).toHaveTextContent('none');
  });
});
