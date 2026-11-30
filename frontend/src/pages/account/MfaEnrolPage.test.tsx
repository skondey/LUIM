import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import MfaEnrolPage, { groupSecret, QR_LABEL } from './MfaEnrolPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const SECRET = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP';
const OTPAUTH_URI = `otpauth://totp/Acme%20Learn:user%40example.com?secret=${SECRET}&issuer=Acme%20Learn`;

const fetchMock = vi.fn();

function mount(enrolment: { secret: string; otpauth_uri: string }) {
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === '/api/auth/mfa/enrol' && init?.method === 'POST') return res(200, enrolment);
    return res(404, { error: 'not_found' });
  });
  return render(
    <MemoryRouter>
      <MfaEnrolPage />
    </MemoryRouter>,
  );
}

describe('MfaEnrolPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders a locally generated QR code of the otpauth URI and keeps the setup key fallback', async () => {
    const { container } = mount({ secret: SECRET, otpauth_uri: OTPAUTH_URI });
    fireEvent.click(screen.getByRole('button', { name: 'Start setup' }));

    const qr = await screen.findByRole('img', { name: QR_LABEL });
    expect(qr.tagName).toBe('FIGURE');
    const svg = qr.querySelector('svg');
    expect(svg).not.toBeNull();
    expect(svg?.querySelectorAll('path').length).toBeGreaterThan(0);
    expect(screen.getByText('Scan this QR code with your authenticator app.')).toBeTruthy();

    // Fallbacks: setup key with copy button, the setup link and the full link text.
    expect(screen.getByLabelText('Setup key').textContent).toBe(groupSecret(SECRET));
    expect(screen.getByRole('button', { name: 'Copy key' })).toBeTruthy();
    expect(screen.getByRole('link', { name: /open the setup link/i }).getAttribute('href')).toBe(OTPAUTH_URI);
    expect(screen.getByText(OTPAUTH_URI)).toBeTruthy();

    // Generated in the browser: no <img> and no request other than the enrol call.
    expect(container.querySelector('img[src*="otpauth"], img[src*="secret"]')).toBeNull();
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/api/auth/mfa/enrol']);
  });

  it('renders no QR code or link when the URI is not an otpauth:// URI', async () => {
    const bad = 'https://example.test/qr?secret=' + SECRET;
    mount({ secret: SECRET, otpauth_uri: bad });
    fireEvent.click(screen.getByRole('button', { name: 'Start setup' }));

    expect((await screen.findByLabelText('Setup key')).textContent).toBe(groupSecret(SECRET));
    expect(screen.queryByRole('img', { name: QR_LABEL })).toBeNull();
    expect(screen.queryByText('Scan this QR code with your authenticator app.')).toBeNull();
    expect(screen.queryByRole('link', { name: /open the setup link/i })).toBeNull();
  });
});
