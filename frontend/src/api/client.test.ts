import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  apiFetch,
  CSRF_HEADER,
  getAccessToken,
  onSessionExpired,
  setAccessToken,
} from './client';

function res(status: number, body?: unknown, headers: Record<string, string> = {}) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(headers),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

function header(call: unknown[], name: string): string | null {
  return new Headers((call[1] as RequestInit).headers).get(name);
}

function setCookie(value: string) {
  Object.defineProperty(document, 'cookie', { configurable: true, get: () => value });
}

describe('apiFetch', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAccessToken('old');
    setCookie('');
  });

  afterEach(() => {
    setAccessToken(null);
    delete (document as unknown as Record<string, unknown>).cookie;
    vi.unstubAllGlobals();
  });

  it('attaches the bearer token and sends credentials', async () => {
    fetchMock.mockResolvedValueOnce(res(200, { ok: true }));
    await expect(apiFetch('/api/x')).resolves.toEqual({ ok: true });
    expect(header(fetchMock.mock.calls[0], 'Authorization')).toBe('Bearer old');
    expect((fetchMock.mock.calls[0][1] as RequestInit).credentials).toBe('include');
  });

  it('sends the CSRF cookie on POST but not on GET', async () => {
    setCookie('other=1; __Host-ddi_csrf=tok123');
    fetchMock.mockResolvedValue(res(200, {}));
    await apiFetch('/api/x');
    await apiFetch('/api/x', { method: 'POST', body: '{}' });
    expect(header(fetchMock.mock.calls[0], CSRF_HEADER)).toBeNull();
    expect(header(fetchMock.mock.calls[1], CSRF_HEADER)).toBe('tok123');
  });

  it('refreshes once via POST /api/auth/refresh on 401 and retries with the new token', async () => {
    fetchMock
      .mockResolvedValueOnce(res(401, { error: 'authentication_required', message: 'expired' }))
      .mockResolvedValueOnce(res(200, { status: 'signed_in', access_token: 'new', token_type: 'bearer' }))
      .mockResolvedValueOnce(res(200, { id: 1 }));

    await expect(apiFetch('/api/runs/1')).resolves.toEqual({ id: 1 });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[1][0]).toBe('/api/auth/refresh');
    expect((fetchMock.mock.calls[1][1] as RequestInit).method).toBe('POST');
    expect((fetchMock.mock.calls[1][1] as RequestInit).body).toBeUndefined();
    expect(header(fetchMock.mock.calls[2], 'Authorization')).toBe('Bearer new');
    expect(getAccessToken()).toBe('new');
  });

  it('does not loop when the retry is also 401', async () => {
    fetchMock.mockImplementation(async (path: string) =>
      path === '/api/auth/refresh' ? res(200, { access_token: 'new' }) : res(401, { detail: 'nope' }),
    );
    await expect(apiFetch('/api/x')).rejects.toMatchObject({ status: 401, message: 'nope' });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('clears the token and emits session expiry when refresh fails', async () => {
    const expired = vi.fn();
    const unsubscribe = onSessionExpired(expired);
    fetchMock.mockResolvedValue(res(401, { error: 'signin_required', message: 'Sign in again.' }));
    await expect(apiFetch('/api/x')).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(2); // original + refresh, no retry
    expect(getAccessToken()).toBeNull();
    expect(expired).toHaveBeenCalledTimes(1);
    unsubscribe();
  });

  it('shares one refresh across concurrent 401s', async () => {
    let refreshCalls = 0;
    fetchMock.mockImplementation(async (path: string, init: RequestInit) => {
      if (path === '/api/auth/refresh') {
        refreshCalls += 1;
        return res(200, { access_token: 'new' });
      }
      return new Headers(init.headers).get('Authorization') === 'Bearer new' ? res(200, {}) : res(401, {});
    });
    await Promise.all([apiFetch('/a'), apiFetch('/b'), apiFetch('/c')]);
    expect(refreshCalls).toBe(1);
  });

  it('does not refresh on a sign-in 401', async () => {
    fetchMock.mockResolvedValue(res(401, { error: 'invalid_credentials', message: 'bad creds' }));
    await expect(apiFetch('/api/auth/sign-in', { method: 'POST', body: '{}' })).rejects.toThrow('bad creds');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('parses the platform envelope with fields', async () => {
    fetchMock.mockResolvedValueOnce(
      res(422, {
        error: 'invalid_input',
        message: 'The request failed validation.',
        fields: [{ name: 'email', rule: 'value_error' }],
      }),
    );
    await expect(apiFetch('/api/x', { method: 'POST', body: '{}' })).rejects.toMatchObject({
      status: 422,
      code: 'invalid_input',
      message: 'The request failed validation.',
      fields: [{ name: 'email', rule: 'value_error' }],
    });
  });

  it('exposes the 402 plan ref and Retry-After', async () => {
    fetchMock
      .mockResolvedValueOnce(res(402, { error: 'payment_required', message: 'A plan is required.', plan: 'pro' }))
      .mockResolvedValueOnce(res(429, { error: 'too_many_requests', message: 'Slow down.' }, { 'Retry-After': '30' }));
    await expect(apiFetch('/api/courses/1')).rejects.toMatchObject({ status: 402, code: 'payment_required', planRef: 'pro' });
    await expect(apiFetch('/api/x')).rejects.toMatchObject({ status: 429, retryAfter: 30 });
  });

  it('parses the legacy detail shape (string and object)', async () => {
    fetchMock
      .mockResolvedValueOnce(res(404, { detail: 'Course not found', request_id: 'r1' }))
      .mockResolvedValueOnce(res(409, { detail: { error: 'conflict', message: 'Already exists' } }));
    await expect(apiFetch('/api/a')).rejects.toMatchObject({ status: 404, message: 'Course not found', requestId: 'r1' });
    await expect(apiFetch('/api/b')).rejects.toMatchObject({ status: 409, code: 'conflict', message: 'Already exists' });
  });

  it('skipAuth sends no token and never refreshes', async () => {
    fetchMock.mockResolvedValue(res(401, { detail: 'bad creds' }));
    await expect(apiFetch('/api/auth/login', { method: 'POST', skipAuth: true })).rejects.toThrow('bad creds');
    expect(header(fetchMock.mock.calls[0], 'Authorization')).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('never writes the access token to Web Storage', async () => {
    setAccessToken('secret-token');
    fetchMock.mockResolvedValueOnce(res(200, {}));
    await apiFetch('/api/x');
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('secret-token');
    expect(JSON.stringify({ ...localStorage })).not.toContain('secret-token');
  });
});
