import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EmergencyPage from './EmergencyPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const REVOKE_URL = '/api/admin/security/revoke-all-sessions';
const fetchMock = vi.fn();

function mount() {
  let reauthenticated = false;
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (url === '/api/privacy/reauth' && method === 'POST') {
      reauthenticated = true;
      return res(200, { status: 'reauthenticated', method: 'password+mfa', expires_in: 300, expires_at: '2025-01-01T10:05:00+00:00' });
    }
    if (url === REVOKE_URL && method === 'POST') {
      return reauthenticated
        ? res(200, { sessions_revoked: 3, recorded: true })
        : res(403, { error: 'reauth_required', message: 'Sign in again with your password and MFA code.' });
    }
    return res(404, { error: 'not_found', message: 'Not found.' });
  });
  render(
    <MemoryRouter>
      <EmergencyPage />
    </MemoryRouter>,
  );
  return screen.getByRole('form', { name: 'Revoke all Sessions' });
}

const revokeCalls = () => fetchMock.mock.calls.filter(([url]) => url === REVOKE_URL);

describe('EmergencyPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('requires the confirmation phrase before calling the server', () => {
    const form = mount();
    fireEvent.change(within(form).getByLabelText('Confirmation'), { target: { value: 'revoke all' } });
    fireEvent.click(within(form).getByRole('button', { name: 'Revoke all Sessions' }));
    expect(within(form).getByText('Type REVOKE ALL SESSIONS to confirm.')).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('on 403 reauth_required opens the re-auth dialog, then retries and succeeds', async () => {
    const form = mount();
    fireEvent.change(within(form).getByLabelText('Confirmation'), { target: { value: 'REVOKE ALL SESSIONS' } });
    fireEvent.click(within(form).getByRole('button', { name: 'Revoke all Sessions' }));

    const dialog = await screen.findByRole('dialog');
    expect(revokeCalls()).toHaveLength(1);
    expect(JSON.parse(String((revokeCalls()[0][1] as RequestInit).body))).toEqual({ confirm: true });

    fireEvent.change(within(dialog).getByLabelText('Current password'), { target: { value: 'correct horse' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));

    expect(await within(form).findByText(/3 Sessions revoked, including yours/)).toBeTruthy();
    expect(revokeCalls()).toHaveLength(2);
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
