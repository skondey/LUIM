import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setAccessToken } from '../api/client';
import { AuthProvider } from './AuthContext';
import RequireAccess, { type AccessCheck } from './RequireAccess';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

function WhereAmI() {
  const { pathname, search } = useLocation();
  return <p data-testid="location">{`${pathname}${search}`}</p>;
}

const fetchMock = vi.fn();

function mount(answer: AccessCheck | Response, entry = '/courses/docker?tab=1') {
  fetchMock.mockImplementation(async (url: string) => {
    if (url === '/api/auth/refresh') return res(401, { error: 'authentication_required' });
    if (url.startsWith('/api/access/check')) return 'status' in answer ? answer : res(200, answer);
    return res(404);
  });
  render(
    <MemoryRouter initialEntries={[entry]}>
      <AuthProvider>
        <Routes>
          <Route
            path="/courses/:slug"
            element={
              <RequireAccess>
                <p>course content</p>
              </RequireAccess>
            }
          />
          <Route path="*" element={<WhereAmI />} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe('RequireAccess', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    setAccessToken(null);
    vi.unstubAllGlobals();
  });

  it('shows a loading state, then renders children when allowed', async () => {
    mount({ allow: true });
    expect(screen.getByRole('status')).toHaveTextContent(/checking access/i);
    expect(await screen.findByText('course content')).toBeInTheDocument();
    const checks = fetchMock.mock.calls.filter(([url]) => String(url).startsWith('/api/access/check'));
    expect(checks).toHaveLength(1);
    expect(checks[0][0]).toBe('/api/access/check?route=%2Fcourses%2Fdocker');
  });

  it.each<[string, string | null, string]>([
    ['authentication_required', '/sign-in', '/sign-in?next=%2Fcourses%2Fdocker%3Ftab%3D1'],
    ['email_verification_required', '/verify-pending', '/verify-pending'],
    ['payment_required', '/pricing?plan=pro-monthly', '/pricing?plan=pro-monthly'],
    ['payment_required', null, '/pricing'],
    ['mfa_enrolment_required', '/mfa/enrol', '/mfa/enrol'],
    ['terms_acceptance_required', '/legal/accept', '/legal/accept'],
  ])('redirects %s (server redirect %s) to %s', async (reason, redirect, expected) => {
    mount({ allow: false, reason, redirect });
    expect(await screen.findByTestId('location')).toHaveTextContent(expected);
    expect(screen.queryByText('course content')).not.toBeInTheDocument();
  });

  it('ignores an unexpected server redirect target', async () => {
    mount({ allow: false, reason: 'payment_required', redirect: '//evil.example/pricing' });
    expect(await screen.findByTestId('location')).toHaveTextContent(/^\/pricing$/);
  });

  it('shows access denied for refusals without a redirect', async () => {
    mount({ allow: false, reason: 'forbidden', redirect: null });
    expect(await screen.findByRole('alert')).toHaveTextContent(/do not have access/i);
    expect(screen.queryByText('course content')).not.toBeInTheDocument();
  });

  it('shows an error and no content when the check fails', async () => {
    mount(res(503, { error: 'service_unavailable' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not check access/i);
    expect(screen.queryByText('course content')).not.toBeInTheDocument();
  });
});
