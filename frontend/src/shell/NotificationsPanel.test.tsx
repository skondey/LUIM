import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import NotificationsPanel, { NOTIFICATIONS_PANEL_ID } from './NotificationsPanel';

const RUNS = [
  { id: 'run-1', status: 'awaiting_approval', changed_at: '2024-05-01T10:00:00Z' },
  { id: 'run-2', status: 'failed', changed_at: '2024-05-01T09:00:00Z' },
];

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function renderPanel() {
  return render(
    <MemoryRouter>
      <NotificationsPanel />
    </MemoryRouter>,
  );
}

const button = () => screen.getByRole('button', { name: 'Notifications' });
const panel = () => document.getElementById(NOTIFICATIONS_PANEL_ID);

describe('NotificationsPanel', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        if (String(input).includes('/api/me/notifications')) return Promise.resolve(json({ runs: RUNS }));
        return Promise.resolve(json({ error: 'not_found' }, 404));
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('opens on the first press and lists the caller runs', async () => {
    renderPanel();
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    expect(panel()).toHaveAttribute('hidden');

    fireEvent.click(button());

    expect(button()).toHaveAttribute('aria-expanded', 'true');
    expect(panel()).not.toHaveAttribute('hidden');
    expect(await screen.findByRole('link', { name: 'Awaiting approval' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Failed' })).toBeInTheDocument();
  });

  it('closes on Escape and returns focus to the Notifications button', async () => {
    renderPanel();
    fireEvent.click(button());
    const link = await screen.findByRole('link', { name: 'Awaiting approval' });

    link.focus();
    expect(link).toHaveFocus();
    fireEvent.keyDown(link, { key: 'Escape' });

    expect(button()).toHaveAttribute('aria-expanded', 'false');
    expect(panel()).toHaveAttribute('hidden');
    expect(button()).toHaveFocus();
  });

  it('closes on a second press of the button and returns focus to it', async () => {
    renderPanel();
    fireEvent.click(button());
    await screen.findByRole('link', { name: 'Awaiting approval' });

    fireEvent.click(button());

    expect(button()).toHaveAttribute('aria-expanded', 'false');
    expect(panel()).toHaveAttribute('hidden');
    expect(button()).toHaveFocus();
  });

  it('does not react to Escape while it is closed', () => {
    renderPanel();
    button().focus();
    fireEvent.keyDown(button(), { key: 'Escape' });
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    expect(button()).toHaveFocus();
  });
});
