import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import CookieBanner, { COOKIE_CONSENT_PATH, CONSENT_COOKIE, readConsent } from './CookieBanner';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const fetchMock = vi.fn();

function mount(props: { enabled?: boolean } = {}) {
  return render(
    <MemoryRouter>
      <CookieBanner {...props} />
    </MemoryRouter>,
  );
}

function clearConsentCookie() {
  document.cookie = `${CONSENT_COOKIE}=; Path=/; Max-Age=0`;
}

describe('CookieBanner', () => {
  beforeEach(() => {
    clearConsentCookie();
    fetchMock.mockReset();
    fetchMock.mockResolvedValue(res(200, { recorded: true }));
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    clearConsentCookie();
  });

  it('renders nothing when analytics is disabled', () => {
    vi.stubEnv('VITE_ANALYTICS_ENABLED', 'false');
    const { container } = mount();
    expect(container).toBeEmptyDOMElement();
    mount({ enabled: false });
    expect(screen.queryByRole('region', { name: /cookie consent/i })).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('offers accept and reject with nothing pre-selected', () => {
    mount({ enabled: true });
    const accept = screen.getByRole('button', { name: 'Accept' });
    const reject = screen.getByRole('button', { name: 'Reject' });
    for (const button of [accept, reject]) {
      expect(button).not.toHaveAttribute('aria-pressed');
      expect(button).not.toHaveFocus();
    }
    expect(readConsent()).toBeNull();
  });

  it.each(['accept', 'reject'] as const)('stores and posts %s, then hides the banner', async (choice) => {
    mount({ enabled: true });
    fireEvent.click(screen.getByRole('button', { name: choice === 'accept' ? 'Accept' : 'Reject' }));

    expect(screen.queryByRole('region', { name: /cookie consent/i })).toBeNull();
    expect(readConsent()).toBe(choice);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(COOKIE_CONSENT_PATH);
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual({ choice });
  });

  it('stays hidden when a choice is already stored', () => {
    document.cookie = `${CONSENT_COOKIE}=reject; Path=/`;
    mount({ enabled: true });
    expect(screen.queryByRole('region', { name: /cookie consent/i })).toBeNull();
  });
});
