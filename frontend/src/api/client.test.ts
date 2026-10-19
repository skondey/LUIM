import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiFetch, setAuthTokenGetter, setRefreshHandler } from './client';

function res(status: number, body: unknown) {
  return { status, ok: status >= 200 && status < 300, text: async () => JSON.stringify(body) } as Response;
}

function authHeader(call: unknown[]): string | null {
  return new Headers((call[1] as RequestInit).headers).get('Authorization');
}

describe('apiFetch', () => {
  let token: string | null;
  const fetchMock = vi.fn();

  beforeEach(() => {
    token = 'old';
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAuthTokenGetter(() => token);
  });

  afterEach(() => {
    setRefreshHandler(null);
    vi.unstubAllGlobals();
  });

  it('attaches the bearer token', async () => {
    fetchMock.mockResolvedValueOnce(res(200, { ok: true }));
    await expect(apiFetch('/api/x')).resolves.toEqual({ ok: true });
    expect(authHeader(fetchMock.mock.calls[0])).toBe('Bearer old');
  });

  it('refreshes once on 401 and retries with the new token', async () => {
    const refresh = vi.fn(async () => {
      token = 'new';
      return 'new';
    });
    setRefreshHandler(refresh);
    fetchMock.mockResolvedValueOnce(res(401, { detail: 'expired' })).mockResolvedValueOnce(res(200, { id: 1 }));

    await expect(apiFetch('/api/runs/1')).resolves.toEqual({ id: 1 });
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(authHeader(fetchMock.mock.calls[1])).toBe('Bearer new');
  });

  it('does not loop when the retry is also 401', async () => {
    setRefreshHandler(async () => 'new');
    fetchMock.mockResolvedValue(res(401, { detail: 'nope' }));
    await expect(apiFetch('/api/x')).rejects.toMatchObject({ status: 401, message: 'nope' });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('throws without retry when refresh fails', async () => {
    setRefreshHandler(async () => null);
    fetchMock.mockResolvedValue(res(401, {}));
    await expect(apiFetch('/api/x')).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('shares one refresh across concurrent 401s', async () => {
    const refresh = vi.fn(async () => 'new');
    setRefreshHandler(refresh);
    fetchMock.mockImplementation(async (_p: string, init: RequestInit) =>
      new Headers(init.headers).get('Authorization') === 'Bearer new' ? res(200, {}) : res(401, {}),
    );
    await Promise.all([apiFetch('/a'), apiFetch('/b')]);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it('skipAuth sends no token and never refreshes', async () => {
    const refresh = vi.fn(async () => 'new');
    setRefreshHandler(refresh);
    fetchMock.mockResolvedValue(res(401, { detail: 'bad creds' }));
    await expect(apiFetch('/api/auth/login', { method: 'POST', skipAuth: true })).rejects.toThrow('bad creds');
    expect(authHeader(fetchMock.mock.calls[0])).toBeNull();
    expect(refresh).not.toHaveBeenCalled();
  });
});
