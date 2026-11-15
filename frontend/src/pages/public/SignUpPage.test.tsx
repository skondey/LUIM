import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { BRANDING_ASSET_PATH } from '../../branding/snapshot';
import { testDefaultSnapshot } from '../../test/defaultFixture';
import SignUpPage from './SignUpPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const LEGAL = {
  documents: [
    { type: 'terms', version: '2025-01', effective_date: '2025-01-01', url: '/legal/terms' },
    { type: 'privacy', version: '2025-02', effective_date: '2025-02-01', url: '/legal/privacy' },
  ],
};

const fetchMock = vi.fn();

function mount(registerAnswer: Response) {
  fetchMock.mockImplementation(async (url: string) => {
    if (url === '/api/legal') return res(200, LEGAL);
    if (url === '/api/auth/register') return registerAnswer;
    return res(404);
  });
  render(
    <MemoryRouter initialEntries={['/sign-up']}>
      <Routes>
        <Route path="/sign-up" element={<SignUpPage />} />
        <Route path="/verify-pending" element={<p>pending page</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

function input(label: RegExp): HTMLInputElement {
  return screen.getByLabelText(label) as HTMLInputElement;
}

describe('SignUpPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders both legal checkboxes unticked, linking to the legal pages', () => {
    mount(res(202, { status: 'accepted' }));
    const terms = input(/terms of service/i);
    const privacy = input(/privacy policy/i);
    expect(terms.type).toBe('checkbox');
    expect(terms.checked).toBe(false);
    expect(privacy.checked).toBe(false);
    expect(screen.getByRole('link', { name: /terms of service/i }).getAttribute('href')).toBe('/legal/terms');
    expect(screen.getByRole('link', { name: /privacy policy/i }).getAttribute('href')).toBe('/legal/privacy');
  });

  it('shows per-field errors, keeps email and display name, clears the password', async () => {
    mount(
      res(422, {
        error: 'invalid_input',
        message: 'Check the highlighted fields.',
        fields: [
          { name: 'password', rule: 'password_policy' },
          { name: 'legal', rule: 'terms_acceptance_required' },
        ],
      }),
    );
    fireEvent.change(input(/display name/i), { target: { value: 'Ada' } });
    fireEvent.change(input(/^email/i), { target: { value: 'ada@example.com' } });
    fireEvent.change(input(/^password/i), { target: { value: 'short' } });
    fireEvent.click(screen.getByRole('button', { name: /create account/i }));

    await waitFor(() => expect(screen.getAllByRole('alert').length).toBe(2));
    expect(screen.getByText(/12 to 128 printable characters/i)).toBeTruthy();
    expect(screen.getByText(/accept the terms of service and the privacy policy/i)).toBeTruthy();
    expect(input(/^password/i).getAttribute('aria-invalid')).toBe('true');
    expect(input(/^email/i).value).toBe('ada@example.com');
    expect(input(/display name/i).value).toBe('Ada');
    expect(input(/^password/i).value).toBe('');

    const call = fetchMock.mock.calls.find(([url]) => url === '/api/auth/register');
    const sent = JSON.parse(String((call?.[1] as RequestInit).body));
    expect(sent).toEqual({ email: 'ada@example.com', password: 'short', display_name: 'Ada' });
  });

  it('puts the Org Product_Name in the heading and the Logo, with its alt text, above it', () => {
    const base = testDefaultSnapshot();
    if (base === null) throw new Error('The test Default_Branding fixture is not valid.');
    const snapshot = {
      ...base,
      values: {
        ...base.values,
        product_name: 'Acme Learning',
        logo: { kind: 'asset', url: `${BRANDING_ASSET_PATH}org-logo.png` },
        logo_alt: 'Acme logo',
      },
    };
    fetchMock.mockImplementation(async () => res(200, LEGAL));
    const noop = async () => undefined;
    render(
      <BrandingContext.Provider value={contextFrom(snapshot, 'ready', { refresh: noop, applyEffective: () => false })}>
        <MemoryRouter initialEntries={['/sign-up']}>
          <SignUpPage />
        </MemoryRouter>
      </BrandingContext.Provider>,
    );
    expect(screen.getByRole('heading', { level: 1, name: 'Create your Acme Learning account' })).toBeTruthy();
    expect(screen.getByRole('img', { name: 'Acme logo' })).toBeTruthy();
  });

  it('sends the legal versions when both boxes are ticked and goes to verify-pending', async () => {
    mount(res(202, { status: 'accepted' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/legal', expect.anything()));
    fireEvent.change(input(/^email/i), { target: { value: 'ada@example.com' } });
    fireEvent.change(input(/^password/i), { target: { value: 'a long enough passphrase' } });
    fireEvent.click(input(/terms of service/i));
    fireEvent.click(input(/privacy policy/i));
    // Let the legal versions load before submitting.
    await waitFor(() => expect(input(/privacy policy/i).checked).toBe(true));
    await new Promise((r) => setTimeout(r, 0));
    fireEvent.click(screen.getByRole('button', { name: /create account/i }));

    await screen.findByText('pending page');
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/auth/register');
    const sent = JSON.parse(String((call?.[1] as RequestInit).body));
    expect(sent).toEqual({
      email: 'ada@example.com',
      password: 'a long enough passphrase',
      terms_version: '2025-01',
      privacy_version: '2025-02',
    });
  });
});
