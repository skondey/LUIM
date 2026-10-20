import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { changePassword, validatePasswordForm } from './auth';
import { ApiError, setAuthTokenGetter } from './client';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

describe('validatePasswordForm', () => {
  it('accepts a valid change', () => {
    expect(validatePasswordForm({ current: 'old secret 1', next: 'new passphrase', confirm: 'new passphrase' })).toEqual({});
  });

  it('flags missing, short, unchanged and mismatched passwords', () => {
    expect(validatePasswordForm({ current: '', next: 'short', confirm: 'short' })).toEqual({
      current: expect.any(String),
      next: expect.any(String),
    });
    expect(validatePasswordForm({ current: 'same password', next: 'same password', confirm: 'same password' }).next).toBeDefined();
    expect(validatePasswordForm({ current: 'old secret 1', next: 'new passphrase', confirm: 'other' }).confirm).toBeDefined();
  });
});

describe('changePassword', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAuthTokenGetter(() => 'tok');
  });

  afterEach(() => vi.unstubAllGlobals());

  it('POSTs both passwords and resolves on 204', async () => {
    fetchMock.mockResolvedValueOnce(res(204));
    await expect(changePassword({ current_password: 'a', new_password: 'b' })).resolves.toBeUndefined();
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/auth/change-password');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({ current_password: 'a', new_password: 'b' });
  });

  it('surfaces a wrong current password as a 400 ApiError without refreshing', async () => {
    fetchMock.mockResolvedValueOnce(res(400, { detail: 'current password is incorrect' }));
    const err = await changePassword({ current_password: 'x', new_password: 'y' }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(400);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
