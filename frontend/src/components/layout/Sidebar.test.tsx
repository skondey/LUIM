import { fireEvent, render, screen, within } from '@testing-library/react';
import { createRef } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import Sidebar from '../../shell/Sidebar';
import { buildNavSections } from '../../shell/navigation';
import { ShellContext, type ShellValue } from '../../shell/shellContext';
import { MENU_ICONS, NAV_ITEM_IDS } from './menuIcons/registry';

const ALL_ALLOWED_IDS = [
  'runs',
  'consent',
  'upload-recording',
  'record-microphone',
  'voice-profiles',
  'edit-program',
  'admin-console',
  'org-branding',
];

interface Options {
  path?: string;
  allowed?: string[];
  collapsed?: boolean;
  mobile?: boolean;
  drawerOpen?: boolean;
  onToggleCollapsed?: () => void;
  onNavigate?: () => void;
}

function renderSidebar({
  path = '/courses',
  allowed = [],
  collapsed = false,
  mobile = false,
  drawerOpen = false,
  onToggleCollapsed = vi.fn(),
  onNavigate = vi.fn(),
}: Options = {}) {
  const containerRef = createRef<HTMLDivElement>();
  const shell: ShellValue = {
    status: 'ready',
    email: 'ada@example.com',
    displayName: 'Ada Lovelace',
    displayNameStored: true,
    environment: null,
    allowed,
    latestRunId: null,
  };
  const branding = contextFrom(
    {
      values: { promo_cta: 'Create something new', workspace_label: 'Test workspace' },
      sources: {},
      locked_fields: [],
      replaced_colour_fields: [],
      version: 1,
      default_version: '',
    },
    'ready',
    { refresh: async () => undefined, applyEffective: () => false },
  );
  const view = render(
    <BrandingContext.Provider value={branding}>
      <ShellContext.Provider value={shell}>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route
              path="*"
              element={
                <Sidebar
                  containerRef={containerRef}
                  collapsed={collapsed}
                  mobile={mobile}
                  drawerOpen={drawerOpen}
                  onToggleCollapsed={onToggleCollapsed}
                  onNavigate={onNavigate}
                />
              }
            />
            <Route path="/settings" element={<p>Settings page</p>} />
            <Route path="/courses/new" element={<p>Create page</p>} />
          </Routes>
        </MemoryRouter>
      </ShellContext.Provider>
    </BrandingContext.Provider>,
  );
  return { ...view, containerRef, onToggleCollapsed, onNavigate };
}

const mainNav = () => screen.getByRole('navigation', { name: 'Main navigation' });
const menuLinks = () => within(mainNav()).getAllByRole('link');

describe('Sidebar', () => {
  it('shows the seven menu items in order with their visible labels', () => {
    renderSidebar();
    const labels = within(mainNav())
      .getAllByRole('link')
      .map((link) => link.textContent);
    expect(labels.slice(0, 7)).toEqual([
      'Home',
      'Create a course',
      'My learning',
      'Explore',
      'Certificates',
      'Saved',
      'Settings',
    ]);
  });

  it('gives every visible item a Menu_Icon, or the placeholder tile until its glyph exists', () => {
    renderSidebar({ allowed: ['consent'] });
    for (const link of menuLinks()) {
      const hasIcon =
        link.querySelector('[data-menu-icon]') !== null || link.querySelector('[data-menu-icon-placeholder]') !== null;
      expect(hasIcon).toBe(true);
    }
  });

  it('shows Studio and Admin items only when the server allows them', () => {
    const { unmount } = renderSidebar({ allowed: [] });
    expect(screen.queryByRole('link', { name: 'Consent' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Studio' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Admin' })).not.toBeInTheDocument();
    unmount();

    renderSidebar({ allowed: ['consent', 'admin-console'] });
    expect(screen.getByRole('heading', { name: 'Studio' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Consent' })).toHaveAttribute('href', '/consent');
    expect(screen.queryByRole('link', { name: 'Runs' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Admin console' })).toHaveAttribute('href', '/admin/users');
    expect(screen.queryByRole('link', { name: 'Organisation branding' })).not.toBeInTheDocument();
  });

  it('marks only the current item with aria-current', () => {
    renderSidebar({ path: '/courses/docker', allowed: ['consent'] });
    const current = menuLinks().filter((link) => link.getAttribute('aria-current') === 'page');
    expect(current.map((link) => link.textContent)).toEqual(['My learning']);
  });

  it('marks no item on a path without one', () => {
    renderSidebar({ path: '/search' });
    expect(menuLinks().filter((link) => link.hasAttribute('aria-current'))).toHaveLength(0);
  });

  it('shows labels only as accessible names on the collapsed rail', () => {
    renderSidebar({ collapsed: true });
    const home = within(mainNav()).getByRole('link', { name: 'Home' });
    expect(home).toHaveAttribute('aria-label', 'Home');
    expect(home.textContent).toBe('');
  });

  it('calls the collapse handler from the toggle and reports the expanded state', () => {
    const { onToggleCollapsed } = renderSidebar({ collapsed: false });
    const toggle = screen.getByRole('button', { name: 'Collapse sidebar' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveAttribute('aria-controls', 'sidebar-nav');
    fireEvent.click(toggle);
    expect(onToggleCollapsed).toHaveBeenCalledTimes(1);
  });

  it('keeps a closed drawer out of view and out of the accessibility tree', () => {
    const { containerRef } = renderSidebar({ mobile: true, drawerOpen: false });
    expect(containerRef.current).toHaveAttribute('inert');
    expect(containerRef.current).toHaveAttribute('aria-hidden', 'true');
  });

  it('shows the promo button that opens the Create view', () => {
    renderSidebar();
    fireEvent.click(screen.getByRole('button', { name: 'Create something new' }));
    expect(screen.getByText('Create page')).toBeInTheDocument();
  });

  it('links the profile button to Settings', () => {
    renderSidebar();
    const profile = screen.getByRole('link', { name: /Ada Lovelace/ });
    expect(profile).toHaveAttribute('href', '/settings');
    fireEvent.click(profile);
    expect(screen.getByText('Settings page')).toBeInTheDocument();
  });

  it('closes the drawer through the navigation callback when a link is followed', () => {
    const { onNavigate } = renderSidebar({ path: '/courses' });
    fireEvent.click(within(mainNav()).getByRole('link', { name: 'Explore' }));
    expect(onNavigate).toHaveBeenCalled();
  });

  it('lists the Studio and Admin items after the menu items in the order of Req 8.3 and 8.4', () => {
    renderSidebar({ allowed: ALL_ALLOWED_IDS });
    const labels = menuLinks().map((link) => link.textContent);
    expect(labels).toEqual([
      'Home',
      'Create a course',
      'My learning',
      'Explore',
      'Certificates',
      'Saved',
      'Settings',
      'Runs',
      'Consent',
      'Upload recording',
      'Record with microphone',
      'Voice profiles',
      'Edit program',
      'Admin console',
      'Organisation branding',
    ]);
  });

  it('gives each navigation item its own Menu_Icon glyph and its own fill within a section', () => {
    renderSidebar({ allowed: ALL_ALLOWED_IDS });
    const tiles = Array.from(mainNav().querySelectorAll('[data-menu-icon]'));
    expect(tiles).toHaveLength(NAV_ITEM_IDS.length);

    const ids = tiles.map((tile) => tile.getAttribute('data-menu-icon'));
    expect(new Set(ids).size).toBe(NAV_ITEM_IDS.length);

    // The drawn strokes differ from tile to tile, so no two items look alike.
    const drawings = tiles.map((tile) => tile.querySelector('g')?.innerHTML ?? '');
    expect(new Set(drawings).size).toBe(NAV_ITEM_IDS.length);
  });

  it('registers a distinct glyph component for every navigation item id', () => {
    const glyphs = NAV_ITEM_IDS.map((id) => MENU_ICONS[id].glyph);
    expect(new Set(glyphs).size).toBe(NAV_ITEM_IDS.length);
  });

  it('uses a different fill combination for every item in each section', () => {
    for (const section of buildNavSections(null)) {
      const fills = section.items.map((item) => MENU_ICONS[item.id].fill.join('|'));
      expect(new Set(fills).size).toBe(section.items.length);
    }
  });
});
