import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { prefKey } from '../storage/keys';
import DashboardShell, { DRAWER_QUERY } from './DashboardShell';

const USER_ID = 'user-shell-1';

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'user-shell-1', email: 'ada.lovelace@example.com', role: 'author' },
    token: 'token',
    isAuthenticated: true,
    initializing: false,
    signIn: async () => ({ status: 'signed_in' as const }),
    completeMfa: async () => ({ status: 'signed_in' as const }),
    login: async () => ({ status: 'signed_in' as const }),
    signOut: async () => undefined,
  }),
}));

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

let shellBody: Record<string, unknown>;
let requests: { url: string; method: string }[];

function routeFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const url = String(input);
  const method = init?.method ?? 'GET';
  requests.push({ url, method });
  if (url.includes('/api/me/shell')) return Promise.resolve(json(shellBody));
  if (url.includes('/api/access/check')) return Promise.resolve(json({ allow: true }));
  if (url.includes('/api/legal')) return Promise.resolve(json({ documents: [] }));
  if (url.includes('/api/me/display-name') && method === 'PUT') {
    return Promise.resolve(json({ display_name: 'Ada' }));
  }
  return Promise.resolve(json({ error: 'not_found' }, 404));
}

function renderShell(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route element={<DashboardShell />}>
          <Route index element={<p>Home body</p>} />
          <Route path="courses/new" element={<p>Create body</p>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe('DashboardShell', () => {
  beforeEach(() => {
    window.localStorage.clear();
    requests = [];
    shellBody = {
      display_name: 'ada.lovelace',
      display_name_stored: true,
      environment: 'staging',
      nav: { allowed: [] },
      latest_run_id: null,
    };
    vi.stubGlobal('fetch', vi.fn(routeFetch));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('puts the skip link first and exposes the banner, main, navigation and contentinfo landmarks', async () => {
    const { container } = renderShell('/courses/new');
    expect(await screen.findByText('Create body')).toBeInTheDocument();

    const firstLink = container.querySelector('a');
    expect(firstLink).toHaveTextContent('Skip to main content');
    expect(screen.getByRole('banner')).toBeInTheDocument();
    expect(screen.getByRole('main')).toHaveAttribute('id', 'main');
    expect(screen.getByRole('contentinfo')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument();
  });

  it('moves focus to the main area when the skip link is followed', async () => {
    renderShell('/courses/new');
    await screen.findByText('Create body');
    fireEvent.click(screen.getByRole('link', { name: 'Skip to main content' }));
    expect(screen.getByRole('main')).toHaveFocus();
  });

  it('marks Create a course as the current item and hides Studio and Admin items the server does not allow', async () => {
    renderShell('/courses/new');
    await screen.findByText('Create body');
    const nav = screen.getByRole('navigation', { name: 'Main navigation' });
    expect(within(nav).getByRole('link', { name: 'Create a course' })).toHaveAttribute('aria-current', 'page');
    expect(within(nav).queryByRole('heading', { name: 'Studio' })).not.toBeInTheDocument();
    expect(within(nav).queryByRole('heading', { name: 'Admin' })).not.toBeInTheDocument();
  });

  it('shows the environment as plain text when it is not production', async () => {
    renderShell('/courses/new');
    await screen.findByText('Create body');
    expect(screen.getByText('staging')).toBeInTheDocument();
  });

  it('uploads the browser Display_Name once when the server holds none', async () => {
    window.localStorage.setItem(prefKey('display_name', USER_ID), '  Ada  ');
    shellBody = { ...shellBody, display_name: 'ada.lovelace', display_name_stored: false };
    renderShell('/courses/new');
    await screen.findByText('Create body');
    await waitFor(() =>
      expect(requests.filter((r) => r.url.includes('/api/me/display-name') && r.method === 'PUT')).toHaveLength(1),
    );
  });
});

describe('DashboardShell drawer at 650 px and narrower', () => {
  const originalMatchMedia = window.matchMedia;

  const sidebar = () => document.getElementById('app-sidebar') as HTMLElement;
  const openToggle = () => screen.getByRole('button', { name: 'Open navigation' });

  beforeEach(() => {
    window.localStorage.clear();
    requests = [];
    shellBody = {
      display_name: 'ada.lovelace',
      display_name_stored: true,
      environment: 'staging',
      nav: { allowed: [] },
      latest_run_id: null,
    };
    vi.stubGlobal('fetch', vi.fn(routeFetch));
    // Only the drawer breakpoint matches, so the Sidebar is an off-canvas drawer.
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: (query: string) => ({
        matches: query === DRAWER_QUERY,
        media: query,
        onchange: null,
        addListener: () => undefined,
        removeListener: () => undefined,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        dispatchEvent: () => false,
      }),
    });
  });

  afterEach(() => {
    Object.defineProperty(window, 'matchMedia', { configurable: true, writable: true, value: originalMatchMedia });
    vi.unstubAllGlobals();
  });

  it('keeps a closed drawer inert and hidden from assistive technology', async () => {
    renderShell('/courses/new');
    await screen.findByText('Create body');
    expect(sidebar()).toHaveAttribute('inert');
    expect(sidebar()).toHaveAttribute('aria-hidden', 'true');
  });

  it('opens from the navigation toggle, traps focus in the drawer, and closes on Escape with focus back on the toggle', async () => {
    renderShell('/courses/new');
    await screen.findByText('Create body');

    openToggle().focus();
    fireEvent.click(openToggle());

    expect(screen.getByRole('button', { name: 'Close navigation' })).toHaveAttribute('aria-expanded', 'true');
    expect(sidebar()).not.toHaveAttribute('inert');
    expect(sidebar()).not.toHaveAttribute('aria-hidden');
    expect(sidebar().contains(document.activeElement)).toBe(true);

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });

    expect(screen.getByRole('button', { name: 'Open navigation' })).toHaveFocus();
    expect(sidebar()).toHaveAttribute('inert');
  });

  it('closes the drawer when a navigation link is followed', async () => {
    renderShell('/courses/new');
    await screen.findByText('Create body');

    openToggle().focus();
    fireEvent.click(openToggle());
    fireEvent.click(within(sidebar()).getByRole('link', { name: 'Home' }));

    expect(await screen.findByText('Home body')).toBeInTheDocument();
    expect(sidebar()).toHaveAttribute('inert');
    expect(screen.getByRole('button', { name: 'Open navigation' })).toBeInTheDocument();
  });
});

