import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, Outlet, useLocation } from 'react-router-dom';
import logoWhite from '@brand/logo_white.png';
import { useAuth } from '../auth/AuthContext';
import { getDisplayName, getLastRunId, runIdFromPath, setLastRunId } from '../profile/preferences';
import LegalFooter from './LegalFooter';
import Icon from './layout/Icon';
import MenuIcon from './layout/menuIcons/MenuIcon';
import { ACTIVE_INDICATOR_KEY, brandColor } from './layout/menuIcons/brandTokens';
import { buildNavSections, type NavItem } from './layout/navigation';

/** localStorage key for the collapsed Sidebar preference (a UI preference, not a secret). */
export const SIDEBAR_COLLAPSED_KEY = 'ddi.sidebar.collapsed';
/** Delay before a collapsed-item tooltip opens on hover or focus (Req 14.6; design: within 300 ms). */
export const TOOLTIP_OPEN_DELAY_MS = 150;
/** Grace period so the pointer can cross from the item to its tooltip without closing it. */
const TOOLTIP_CLOSE_GRACE_MS = 100;
const SIDEBAR_NAV_ID = 'sidebar-nav';
/** 4 px active-item bar colour (Req 14.7). */
const ACTIVE_INDICATOR_COLOR = brandColor(ACTIVE_INDICATOR_KEY);

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
  } catch {
    return false;
  }
}

function writeCollapsed(collapsed: boolean) {
  try {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? '1' : '0');
  } catch {
    // Storage unavailable (private mode, quota): the preference just isn't remembered.
  }
}

function SidebarLink({
  item,
  active,
  collapsed,
  onNavigate,
}: {
  item: NavItem;
  active: boolean;
  collapsed: boolean;
  onNavigate: () => void;
}) {
  const linkRef = useRef<HTMLAnchorElement>(null);
  const [tip, setTip] = useState<{ top: number; left: number } | null>(null);
  const engaged = useRef({ link: false, tip: false, focus: false });
  const openTimer = useRef<number | undefined>(undefined);
  const closeTimer = useRef<number | undefined>(undefined);

  const clearTimers = useCallback(() => {
    window.clearTimeout(openTimer.current);
    window.clearTimeout(closeTimer.current);
    openTimer.current = undefined;
    closeTimer.current = undefined;
  }, []);

  const scheduleOpen = () => {
    if (!collapsed) return;
    window.clearTimeout(closeTimer.current);
    window.clearTimeout(openTimer.current);
    openTimer.current = window.setTimeout(() => {
      const r = linkRef.current?.getBoundingClientRect();
      if (r) setTip({ top: r.top + r.height / 2, left: r.right + 8 });
    }, TOOLTIP_OPEN_DELAY_MS);
  };

  const closeIfIdle = () => {
    const s = engaged.current;
    if (s.link || s.tip || s.focus) return;
    window.clearTimeout(openTimer.current);
    window.clearTimeout(closeTimer.current);
    closeTimer.current = window.setTimeout(() => {
      const now = engaged.current;
      if (!now.link && !now.tip && !now.focus) setTip(null);
    }, TOOLTIP_CLOSE_GRACE_MS);
  };

  // Escape closes the tooltip; it reopens on the next hover or focus.
  useEffect(() => {
    if (!tip) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        clearTimers();
        setTip(null);
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [tip, clearTimers]);

  useEffect(() => {
    if (!collapsed) {
      clearTimers();
      setTip(null);
    }
  }, [collapsed, clearTimers]);

  useEffect(() => clearTimers, [clearTimers]);

  return (
    <li>
      <Link
        ref={linkRef}
        to={item.to}
        onClick={onNavigate}
        aria-current={active ? 'page' : undefined}
        aria-label={collapsed ? item.label : undefined}
        onMouseEnter={() => {
          engaged.current.link = true;
          scheduleOpen();
        }}
        onMouseLeave={() => {
          engaged.current.link = false;
          closeIfIdle();
        }}
        onFocus={() => {
          engaged.current.focus = true;
          scheduleOpen();
        }}
        onBlur={() => {
          engaged.current.focus = false;
          closeIfIdle();
        }}
        className={['nav-link relative', collapsed ? 'justify-center' : '', active ? 'font-semibold' : '']
          .filter(Boolean)
          .join(' ')}
      >
        {active && (
          <span
            aria-hidden="true"
            data-active-indicator=""
            className="absolute inset-y-1 left-0 w-1 rounded-r-full"
            style={{ backgroundColor: ACTIVE_INDICATOR_COLOR }}
          />
        )}
        <MenuIcon id={item.id} className="shrink-0" />
        {!collapsed && <span>{item.label}</span>}
      </Link>
      {collapsed &&
        tip &&
        createPortal(
          // Same text as the link's aria-label, so it is not wired as a description (no double announcement).
          <span
            role="tooltip"
            onMouseEnter={() => {
              engaged.current.tip = true;
              window.clearTimeout(closeTimer.current);
            }}
            onMouseLeave={() => {
              engaged.current.tip = false;
              closeIfIdle();
            }}
            style={{ position: 'fixed', top: tip.top, left: tip.left, transform: 'translateY(-50%)' }}
            className="z-50 whitespace-nowrap rounded-lg border border-white/10 bg-brand-night px-2.5 py-1.5 text-sm font-medium text-white shadow-glow-blue"
          >
            {item.label}
          </span>,
          document.body,
        )}
    </li>
  );
}

function Sidebar({
  pathname,
  onNavigate,
  collapsed,
  onToggleCollapsed,
}: {
  pathname: string;
  onNavigate: () => void;
  collapsed: boolean;
  /** Omitted in the mobile drawer, which is always expanded. */
  onToggleCollapsed?: () => void;
}) {
  const { user, signOut } = useAuth();
  const sections = buildNavSections(user ? getLastRunId(user.id) : null);
  const displayName = user ? getDisplayName(user.id) : null;

  return (
    <div className="on-dark flex h-full flex-col">
      <div className={['flex items-center gap-3 pb-4 pt-6', collapsed ? 'justify-center px-3' : 'px-5'].join(' ')}>
        <img src={logoWhite} alt="Desert Diamond" className="h-10 w-auto max-w-full" />
        <div className={collapsed ? 'sr-only' : 'leading-tight'}>
          <p className="font-heading text-lg font-semibold text-white">DDI-Ai</p>
          <p className="text-xs text-white/70">Course Studio</p>
        </div>
      </div>

      {onToggleCollapsed && (
        <div className={['hidden px-3 lg:flex', collapsed ? 'justify-center' : 'justify-end'].join(' ')}>
          <button
            type="button"
            onClick={onToggleCollapsed}
            aria-expanded={!collapsed}
            aria-controls={SIDEBAR_NAV_ID}
            aria-label="Sidebar labels"
            className="btn-ghost px-3"
          >
            <Icon name="menu" className="h-4 w-4" />
          </button>
        </div>
      )}

      <nav id={SIDEBAR_NAV_ID} aria-label="Main" className="flex-1 overflow-y-auto px-3 pb-4">
        {sections.map((section) => (
          <div key={section.id}>
            <h2 id={`nav-${section.id}`} className={collapsed ? 'sr-only' : 'nav-heading font-sans'}>
              {section.title}
            </h2>
            <ul aria-labelledby={`nav-${section.id}`} className={collapsed ? 'space-y-1 pt-3' : 'space-y-1'}>
              {section.items.map((item) => (
                <SidebarLink
                  key={item.id}
                  item={item}
                  active={item.isActive(pathname)}
                  collapsed={collapsed}
                  onNavigate={onNavigate}
                />
              ))}
            </ul>
          </div>
        ))}
      </nav>

      {user && (
        <div className={['border-t border-white/10 py-4', collapsed ? 'px-3' : 'px-5'].join(' ')}>
          <div className={['flex items-center gap-3', collapsed ? 'justify-center' : ''].join(' ')}>
            <span
              aria-hidden="true"
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand-accent font-semibold text-brand-navy"
            >
              {(displayName || user.email).charAt(0).toUpperCase()}
            </span>
            <div className={collapsed ? 'sr-only' : 'min-w-0'}>
              <p className="sr-only">Signed in as</p>
              {displayName && <p className="truncate text-sm font-semibold text-white">{displayName}</p>}
              <p className="truncate text-sm text-white/80" title={user.email}>
                {user.email}
              </p>
              <span className="badge-on-dark mt-1 capitalize">{user.role}</span>
            </div>
          </div>
          <button
            type="button"
            onClick={signOut}
            aria-label={collapsed ? 'Sign out' : undefined}
            className="btn-ghost mt-4 w-full"
          >
            <Icon name="logout" className="h-4 w-4" />
            {!collapsed && 'Sign out'}
          </button>
        </div>
      )}
    </div>
  );
}

export default function Layout() {
  const { user } = useAuth();
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLDivElement>(null);
  // The mobile drawer always shows labels; collapsing applies to the desktop column.
  const sidebarCollapsed = collapsed && !open;

  useEffect(() => writeCollapsed(collapsed), [collapsed]);

  // Remember the run being viewed so the sidebar "Runs" link can return to it.
  useEffect(() => {
    const runId = runIdFromPath(pathname);
    if (runId && user) setLastRunId(user.id, runId);
  }, [pathname, user]);

  // Close the mobile drawer on navigation.
  useEffect(() => setOpen(false), [pathname]);

  const close = useCallback((restoreFocus: boolean) => {
    setOpen(false);
    if (restoreFocus) toggleRef.current?.focus();
  }, []);

  useEffect(() => {
    if (!open) return;
    drawerRef.current?.querySelector<HTMLElement>('a, button')?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close(true);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, close]);

  return (
    <div className="app-shell flex flex-col lg:flex-row">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-brand-gold focus:px-3 focus:py-2 focus:font-semibold focus:text-brand-navy"
      >
        Skip to main content
      </a>

      {/* Mobile top bar */}
      <div className="on-dark sticky top-0 z-30 flex items-center justify-between border-b border-white/10 bg-brand-night/95 px-4 py-3 backdrop-blur lg:hidden">
        <Link to="/courses" className="flex items-center gap-2">
          <img src={logoWhite} alt="Desert Diamond" className="h-8 w-auto" />
          <span className="font-heading text-base font-semibold text-white">DDI-Ai</span>
        </Link>
        <button
          ref={toggleRef}
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          aria-controls="app-sidebar"
          className="btn-ghost px-3"
        >
          <Icon name={open ? 'close' : 'menu'} />
          <span className="sr-only">{open ? 'Close navigation' : 'Open navigation'}</span>
        </button>
      </div>

      {open && (
        <button
          type="button"
          aria-label="Close navigation"
          tabIndex={-1}
          onClick={() => close(true)}
          className="fixed inset-0 z-30 bg-brand-ink/60 lg:hidden"
        />
      )}

      <aside
        id="app-sidebar"
        ref={drawerRef}
        aria-label="Sidebar"
        className={[
          'z-40 shrink-0 border-r border-white/10 bg-brand-night transition-[width] duration-200 motion-reduce:transition-none',
          sidebarCollapsed ? 'w-20' : 'w-72',
          // Mobile: off-canvas drawer, hidden (also from assistive tech) while closed.
          open ? 'fixed inset-y-0 left-0 block overflow-y-auto shadow-glow-blue' : 'hidden',
          // Desktop: always visible, sticky full-height column.
          'lg:sticky lg:top-0 lg:block lg:h-screen lg:bg-brand-night/70 lg:shadow-none lg:backdrop-blur',
        ].join(' ')}
      >
        <Sidebar
          pathname={pathname}
          onNavigate={() => close(false)}
          collapsed={sidebarCollapsed}
          onToggleCollapsed={open ? undefined : () => setCollapsed((c) => !c)}
        />
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <main id="main" tabIndex={-1} className="flex-1 px-3 py-4 focus:outline-none sm:px-6 sm:py-6 lg:px-10 lg:py-8">
          <div className="content-surface mx-auto max-w-6xl">
            <Outlet />
          </div>
        </main>
        <footer className="px-4 pb-6 text-center text-sm text-white/70">
          <LegalFooter />
          <p>DDI-Ai Course Studio · Desert Diamond · Discovery and Pursuit</p>
        </footer>
      </div>
    </div>
  );
}
