import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import SessionsPage from './SessionsPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const SESSIONS = {
  sessions: [
    {
      id: 's1',
      device: 'Firefox on Linux',
      approx_location: 'Phoenix, US',
      created_at: '2025-01-01T10:00:00Z',
      last_used_at: '2025-01-02T10:00:00Z',
      current: true,
    },
    {
      id: 's2',
      device: '<img src=x onerror=alert(1)> Safari on iOS',
      approx_location: null,
      created_at: '2025-01-01T09:00:00Z',
      last_used_at: '2025-01-01T12:00:00Z',
      current: false,
    },
  ],
};

const fetchMock = vi.fn();

function mount() {
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === '/api/me/sessions' && (init?.method ?? 'GET') === 'GET') return res(200, SESSIONS);
    if (url === '/api/me/sessions/s2' && init?.method === 'DELETE') return res(204);
    return res(404, { error: 'not_found' });
  });
  return render(
    <MemoryRouter>
      <SessionsPage />
    </MemoryRouter>,
  );
}

describe('SessionsPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists sessions, marks the current one and renders device text literally', async () => {
    const { container } = mount();
    const list = await screen.findByRole('list', { name: 'Sessions' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(2);

    expect(within(rows[0]).getByText('Firefox on Linux')).toBeTruthy();
    expect(within(rows[0]).getByText('Phoenix, US')).toBeTruthy();
    expect(within(rows[0]).getByText('This device')).toBeTruthy();

    expect(within(rows[1]).queryByText('This device')).toBeNull();
    expect(within(rows[1]).getByText('Location unknown')).toBeTruthy();
    expect(within(rows[1]).getByText(/<img src=x onerror=alert\(1\)> Safari on iOS/)).toBeTruthy();
    expect(container.querySelector('img[src="x"]')).toBeNull();
  });

  it('revoking a session calls the API and removes the row', async () => {
    mount();
    const list = await screen.findByRole('list', { name: 'Sessions' });
    const other = within(list).getAllByRole('listitem')[1];
    fireEvent.click(within(other).getByRole('button', { name: /sign out/i }));

    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(1));
    expect(screen.queryByText(/Safari on iOS/)).toBeNull();
    expect(screen.getByText('This device')).toBeTruthy();

    const call = fetchMock.mock.calls.find(([url]) => url === '/api/me/sessions/s2');
    expect((call?.[1] as RequestInit).method).toBe('DELETE');
  });
});
