import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '../../shell/ToastProvider';
import DisplayNameForm, { SAVE_FAILED_MESSAGE } from './DisplayNameForm';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function renderForm(onSaved = vi.fn()) {
  render(
    <ToastProvider>
      <DisplayNameForm current="Ada" onSaved={onSaved} />
    </ToastProvider>,
  );
  return { onSaved, input: screen.getByLabelText('Display name') as HTMLInputElement };
}

describe('DisplayNameForm', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    ['   ', 'Enter a display name.'],
    ['Ada\u0007Lovelace', 'The display name cannot contain control characters.'],
    ['a'.repeat(81), 'The display name must be 80 characters or fewer.'],
  ])('rejects %j without sending a request', (value, message) => {
    const { input } = renderForm();
    fireEvent.change(input, { target: { value } });
    fireEvent.click(screen.getByRole('button', { name: 'Save display name' }));
    expect(screen.getByRole('alert')).toHaveTextContent(message);
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('saves the trimmed name, reports the stored name and confirms with a Toast', async () => {
    fetchMock.mockResolvedValue(json({ display_name: 'Grace Hopper' }));
    const { input, onSaved } = renderForm();
    fireEvent.change(input, { target: { value: '  Grace Hopper  ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save display name' }));

    expect(await screen.findByText('Display name saved.')).toBeInTheDocument();
    expect(onSaved).toHaveBeenCalledWith('Grace Hopper');
    const body = JSON.parse(String(fetchMock.mock.calls[0][1].body));
    expect(body).toEqual({ display_name: 'Grace Hopper' });
  });

  it('keeps the typed text and reports the failure when the server does not store the name', async () => {
    fetchMock.mockResolvedValue(json({ error: 'server_error' }, 500));
    const { input, onSaved } = renderForm();
    fireEvent.change(input, { target: { value: 'Grace' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save display name' }));

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(SAVE_FAILED_MESSAGE));
    expect(input).toHaveValue('Grace');
    expect(onSaved).not.toHaveBeenCalled();
  });
});
