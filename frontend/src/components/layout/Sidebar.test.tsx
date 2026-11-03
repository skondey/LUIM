import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import Layout, { SIDEBAR_COLLAPSED_KEY } from '../Layout';
import { ACTIVE_INDICATOR_KEY, brandColor } from './menuIcons/brandTokens';
import { buildNavSections } from './navigation';

const fetchMock = vi.fn();

function mount(entry = '/courses') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <AuthProvider>
        <Routes>
          <Route element={<Layout />}>
            <Route path="*" element={<p>page</p>} />
          </Route>
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

const mainNav = () => screen.getByRole('navigation', { name: 'Main' });
const navItems = () => buildNavSections(null).flatMap((s) => s.items);
const toggle = () => screen.getByRole('button', { name: 'Sidebar labels' });
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

describe('Sidebar', () => {
  beforeEach(() => {
    window.localStorage.clear();
    fetchMock.mockReset();
    // Signed out: refresh fails, so the Sidebar renders without a user.
    fetchMock.mockResolvedValue({
      status: 401,
      ok: false,
      headers: new Headers(),
      text: async () => JSON.stringify({ error: 'authentication_required' }),
    } as Response);
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows a Menu_Icon and a visible label on every item while expanded', () => {
    mount();
    for (const item of navItems()) {
      const link = within(mainNav()).getByRole('link', { name: item.label });
      expect(link).not.toHaveAttribute('aria-label');
      expect(link).toHaveTextContent(item.label);
      expect(link.querySelector(`svg[data-menu-icon="${item.id}"]`)).toHaveAttribute('aria-hidden', 'true');
    }
  });

  it('collapses and expands with the toggle and remembers the choice', () => {
    const { unmount } = mount();
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(toggle()).toHaveAttribute('aria-controls', mainNav().id);

    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY)).toBe('1');

    unmount();
    mount();
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY)).toBe('0');
  });

  it('gives each collapsed item an aria-label equal to its label and hides the text', () => {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, '1');
    mount();
    for (const item of navItems()) {
      const link = within(mainNav()).getByRole('link', { name: item.label });
      expect(link).toHaveAttribute('aria-label', item.label);
      expect(link.textContent).toBe('');
    }
  });

  it('opens a tooltip within 300 ms on focus, keeps it while focused and closes it on Escape', async () => {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, '1');
    mount();
    const link = within(mainNav()).getByRole('link', { name: 'Consent' });

    act(() => link.focus());
    await waitFor(() => expect(screen.getByRole('tooltip')).toHaveTextContent('Consent'), { timeout: 300 });

    // Pointer passing over and away does not close it while the item still has focus.
    fireEvent.mouseEnter(link);
    fireEvent.mouseLeave(link);
    await act(() => sleep(200));
    expect(screen.getByRole('tooltip')).toHaveTextContent('Consent');

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    expect(link).toHaveFocus();
  });

  it('opens a tooltip on hover and shows none while expanded', async () => {
    mount();
    const expandedLink = within(mainNav()).getByRole('link', { name: 'Consent' });
    fireEvent.mouseEnter(expandedLink);
    await act(() => sleep(200));
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    fireEvent.mouseLeave(expandedLink);

    fireEvent.click(toggle());
    const link = within(mainNav()).getByRole('link', { name: 'Voice profiles' });
    fireEvent.mouseEnter(link);
    await waitFor(() => expect(screen.getByRole('tooltip')).toHaveTextContent('Voice profiles'), { timeout: 300 });
  });

  it('marks only the active item with a 4 px accent bar and semibold text', () => {
    mount('/consent');
    const active = within(mainNav()).getByRole('link', { name: 'Consent' });
    expect(active).toHaveAttribute('aria-current', 'page');
    expect(active).toHaveClass('font-semibold');
    const bar = active.querySelector<HTMLElement>('[data-active-indicator]');
    expect(bar).not.toBeNull();
    expect(bar).toHaveClass('w-1');
    const expected = document.createElement('span');
    expected.style.backgroundColor = brandColor(ACTIVE_INDICATOR_KEY);
    expect(bar!.style.backgroundColor).toBe(expected.style.backgroundColor);

    for (const item of navItems().filter((i) => i.label !== 'Consent')) {
      const link = within(mainNav()).getByRole('link', { name: item.label });
      expect(link).not.toHaveAttribute('aria-current');
      expect(link).not.toHaveClass('font-semibold');
      expect(link.querySelector('[data-active-indicator]')).toBeNull();
    }
  });
});
