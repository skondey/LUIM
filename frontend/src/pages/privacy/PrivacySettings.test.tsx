import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import PrivacySettings from './PrivacySettings';

const signOut = vi.fn(async () => {});
vi.mock('../../auth/AuthContext', () => ({
  useAuth: () => ({ signOut }),
}));

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const CATEGORIES = {
  categories: [
    {
      id: 'email',
      label: 'Email address',
      purpose: 'Signing in and account notices',
      retention: 'Until the account is deleted',
      retention_key: null,
      retention_hours: null,
    },
    {
      id: 'ip',
      label: '<b>IP address</b>',
      purpose: 'Security monitoring',
      retention: '90 days',
      retention_key: 'security_logs',
      retention_hours: 2160,
    },
  ],
};

const PENDING_EXPORT = {
  id: 'x1',
  kind: 'export',
  status: 'pending',
  requested_at: '2025-01-01T10:00:00Z',
  completed_at: null,
  expires_at: null,
  downloadable: false,
};

const fetchMock = vi.fn();

interface Scenario {
  exportAllowed?: boolean;
  exports?: unknown[];
  /** Number of POST /exports calls answered with 403 reauth_required before succeeding. */
  reauthFailures?: number;
}

function mount({ exportAllowed = true, exports = [], reauthFailures = 0 }: Scenario = {}) {
  let state = { exports, allowed: exportAllowed };
  let failuresLeft = reauthFailures;
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (url === '/api/privacy/categories' && method === 'GET') return res(200, CATEGORIES);
    if (url === '/api/privacy/exports' && method === 'GET') {
      return res(200, { exports: state.exports, export_allowed: state.allowed });
    }
    if (url === '/api/privacy/deletions' && method === 'GET') return res(200, { deletions: [] });
    if (url === '/api/privacy/exports' && method === 'POST') {
      if (failuresLeft > 0) {
        failuresLeft -= 1;
        return res(403, { error: 'reauth_required', message: 'Confirm your password to continue.' });
      }
      state = { exports: [PENDING_EXPORT], allowed: false };
      return res(201, { export: PENDING_EXPORT });
    }
    if (url === '/api/privacy/reauth' && method === 'POST') {
      return res(200, {
        status: 'reauthenticated',
        method: 'password',
        expires_in: 300,
        expires_at: '2025-01-01T10:05:00Z',
      });
    }
    return res(404, { error: 'not_found' });
  });
  return render(
    <MemoryRouter>
      <PrivacySettings />
    </MemoryRouter>,
  );
}

const exportPosts = () =>
  fetchMock.mock.calls.filter(([url, init]) => url === '/api/privacy/exports' && (init as RequestInit)?.method === 'POST');

describe('PrivacySettings', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    signOut.mockClear();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders each data category with its purpose and retention, as literal text', async () => {
    const { container } = mount();
    const list = await screen.findByRole('list', { name: 'Data categories' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText('Email address')).toBeTruthy();
    expect(within(rows[0]).getByText('Signing in and account notices')).toBeTruthy();
    expect(within(rows[0]).getByText('Until the account is deleted')).toBeTruthy();
    expect(within(rows[1]).getByText('<b>IP address</b>')).toBeTruthy();
    expect(within(rows[1]).getByText('90 days')).toBeTruthy();
    expect(container.querySelector('li b')).toBeNull();
  });

  it('disables the export button while an export is pending', async () => {
    mount({ exportAllowed: false, exports: [PENDING_EXPORT] });
    const list = await screen.findByRole('list', { name: 'Exports' });
    expect(within(list).getByText('Pending')).toBeTruthy();
    expect(within(list).queryByRole('button', { name: 'Download' })).toBeNull();
    const button = screen.getByRole('button', { name: 'Request export' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });

  it('opens the re-auth dialog on 403 reauth_required and retries the export after success', async () => {
    mount({ reauthFailures: 1 });
    const button = (await screen.findByRole('button', { name: 'Request export' })) as HTMLButtonElement;
    await waitFor(() => expect(button.disabled).toBe(false));
    fireEvent.click(button);

    const dialog = await screen.findByRole('dialog');
    expect(exportPosts()).toHaveLength(1);
    fireEvent.change(within(dialog).getByLabelText('Current password'), { target: { value: 'correct horse' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));

    await waitFor(() => expect(exportPosts()).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const list = await screen.findByRole('list', { name: 'Exports' });
    expect(within(list).getByText('Pending')).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Request export' }) as HTMLButtonElement).disabled).toBe(true);

    const reauthCall = fetchMock.mock.calls.find(([url]) => url === '/api/privacy/reauth');
    expect(JSON.parse(String((reauthCall?.[1] as RequestInit).body))).toEqual({ password: 'correct horse' });
  });
});
