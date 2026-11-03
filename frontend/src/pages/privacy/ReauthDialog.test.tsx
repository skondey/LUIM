import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ReauthDialog from './ReauthDialog';
import type { ReauthResult } from './privacyApi';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const OK: ReauthResult = {
  status: 'reauthenticated',
  method: 'password',
  expires_in: 300,
  expires_at: '2025-01-01T10:05:00+00:00',
};

const fetchMock = vi.fn();

function Harness({ onSuccess }: { onSuccess: (r: ReauthResult) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Download my data
      </button>
      <ReauthDialog
        open={open}
        onClose={() => setOpen(false)}
        onSuccess={(r) => {
          onSuccess(r);
          setOpen(false);
        }}
      />
    </>
  );
}

function openDialog(onSuccess = vi.fn()) {
  render(<Harness onSuccess={onSuccess} />);
  const opener = screen.getByRole('button', { name: 'Download my data' });
  opener.focus();
  fireEvent.click(opener);
  return { opener, onSuccess };
}

function bodyOf(call: unknown[]): Record<string, unknown> {
  return JSON.parse(String((call[1] as RequestInit).body));
}

describe('ReauthDialog', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('is a labelled modal that takes focus on open and returns it on cancel', () => {
    const { opener } = openDialog();
    const dialog = screen.getByRole('dialog', { name: 'Confirm it is you' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(screen.getByLabelText('Current password')).toHaveFocus();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('closes on Escape and returns focus to the opener', () => {
    const { opener } = openDialog();
    fireEvent.keyDown(screen.getByLabelText('Current password'), { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('keeps Tab focus inside the dialog', () => {
    openDialog();
    const cancel = screen.getByRole('button', { name: 'Cancel' });
    cancel.focus();
    fireEvent.keyDown(cancel, { key: 'Tab' });
    expect(screen.getByLabelText('Current password')).toHaveFocus();
    fireEvent.keyDown(screen.getByLabelText('Current password'), { key: 'Tab', shiftKey: true });
    expect(cancel).toHaveFocus();
  });

  it('reveals and focuses the code field on mfa_code_required, then sends the code', async () => {
    fetchMock
      .mockResolvedValueOnce(res(400, { error: 'mfa_code_required', message: 'MFA code required.' }))
      .mockResolvedValueOnce(res(200, OK));
    const { onSuccess } = openDialog();

    expect(screen.queryByLabelText('Authentication code')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'correct horse' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));

    const codeField = await screen.findByLabelText('Authentication code');
    await waitFor(() => expect(codeField).toHaveFocus());
    expect(screen.getByRole('alert')).toHaveTextContent('authenticator app');
    expect(bodyOf(fetchMock.mock.calls[0])).toEqual({ password: 'correct horse' });

    fireEvent.change(codeField, { target: { value: '123456' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(OK));
    expect(bodyOf(fetchMock.mock.calls[1])).toEqual({ password: 'correct horse', code: '123456' });
  });

  it('calls onSuccess after a correct password and posts to /api/privacy/reauth', async () => {
    fetchMock.mockResolvedValueOnce(res(200, OK));
    const { opener, onSuccess } = openDialog();

    fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'pw' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));

    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(OK));
    expect(fetchMock.mock.calls[0][0]).toBe('/api/privacy/reauth');
    expect((fetchMock.mock.calls[0][1] as RequestInit).method).toBe('POST');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(opener).toHaveFocus();
  });

  it('shows the lockout wait from account_locked', async () => {
    fetchMock.mockResolvedValueOnce(res(429, { error: 'account_locked', message: 'Locked.', retry_after_s: 60 }));
    openDialog();
    fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'pw' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Try again in 60 seconds.');
  });
});
