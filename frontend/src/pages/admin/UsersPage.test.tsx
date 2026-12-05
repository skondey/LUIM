import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import UsersPage from './UsersPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const USER = {
  id: 'u1',
  masked_email: 'a***@example.com',
  role: 'student',
  is_active: true,
  email_verified: true,
  deletion_state: null,
};

const CREATED_USER = {
  id: 'u2',
  masked_email: 'n***@example.com',
  role: 'admin',
  is_active: true,
  email_verified: false,
  deletion_state: null,
};
const fetchMock = vi.fn();

function mount() {
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (url === '/api/admin/users' && method === 'POST') return res(201, CREATED_USER);
    if (url === '/api/admin/users?email=ada%40example.com' && method === 'GET') return res(200, { users: [USER] });
    if (url === '/api/admin/users/u1/reveal-email' && method === 'POST') return res(200, { id: 'u1', email: 'ada@example.com' });
    if (url === '/api/admin/credits/adjust' && method === 'POST') {
      return res(422, {
        error: 'validation_failed',
        message: 'Some fields are invalid.',
        fields: [{ name: 'reason', rule: 'reason_contains_email' }],
      });
    }
    return res(404, { error: 'not_found', message: 'Not found.' });
  });
  render(
    <MemoryRouter>
      <UsersPage />
    </MemoryRouter>,
  );
}

async function search() {
  const form = screen.getByRole('form', { name: 'Find a user' });
  fireEvent.change(within(form).getByLabelText('Email address'), { target: { value: 'ada@example.com' } });
  fireEvent.click(within(form).getByRole('button', { name: 'Search' }));
  return screen.findByRole('list', { name: 'Search results' });
}

describe('UsersPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('search shows the masked address, role and status, never the full address', async () => {
    mount();
    const list = await search();
    const row = within(list).getByRole('listitem');
    expect(within(row).getByText('a***@example.com')).toBeTruthy();
    expect(within(row).getByText('Learner')).toBeTruthy();
    expect(within(row).getByText(/Active/)).toBeTruthy();
    expect(screen.queryByText('ada@example.com')).toBeNull();
  });

  it('reveal email shows the full address', async () => {
    mount();
    await search();
    fireEvent.click(screen.getByRole('button', { name: 'Reveal email' }));
    expect(await screen.findByText('ada@example.com')).toBeTruthy();
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/admin/users/u1/reveal-email');
    expect((call?.[1] as RequestInit).method).toBe('POST');
  });

  it('allows an Admin to create a user and assign the Admin permission', async () => {
    mount();
    const form = screen.getByRole('form', { name: 'Create user' });
    fireEvent.change(within(form).getByLabelText('Email address'), { target: { value: 'new@example.com' } });
    fireEvent.change(within(form).getByLabelText('Temporary password'), { target: { value: 'Temporary password 123!' } });
    fireEvent.change(within(form).getByLabelText('Permission'), { target: { value: 'admin' } });
    fireEvent.change(within(form).getByLabelText('Reason'), { target: { value: 'Create the admin account' } });
    fireEvent.click(within(form).getByRole('button', { name: 'Create user' }));

    expect(await screen.findByText('User created. They must verify their email before using the account.')).toBeTruthy();
    expect((await screen.findAllByText('n***@example.com')).length).toBeGreaterThan(0);
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/admin/users');
    expect(JSON.parse((call?.[1] as RequestInit).body as string)).toEqual({
      email: 'new@example.com',
      password: 'Temporary password 123!',
      role: 'admin',
      reason: 'Create the admin account',
    });
  });
  it('a Credit adjust field error is shown next to the field and the typed values are kept', async () => {
    mount();
    await search();
    const form = screen.getByRole('form', { name: 'Adjust Credits' });
    const amount = within(form).getByLabelText('Amount') as HTMLInputElement;
    const reason = within(form).getByLabelText('Reason') as HTMLTextAreaElement;
    fireEvent.change(amount, { target: { value: '-250' } });
    fireEvent.change(reason, { target: { value: 'Refund requested by ada@example.com' } });
    fireEvent.click(within(form).getByRole('button', { name: 'Adjust Credits' }));

    expect(await within(form).findByText('The reason must not contain an email address.')).toBeTruthy();
    expect(reason.getAttribute('aria-invalid')).toBe('true');
    expect(amount.value).toBe('-250');
    expect(reason.value).toBe('Refund requested by ada@example.com');

    const call = fetchMock.mock.calls.find(([url]) => url === '/api/admin/credits/adjust');
    expect(JSON.parse((call?.[1] as RequestInit).body as string)).toEqual({
      user_id: 'u1',
      amount: -250,
      reason: 'Refund requested by ada@example.com',
    });
  });
});
