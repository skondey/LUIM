import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, Outlet, useLocation } from 'react-router-dom';
import logoWhite from '@brand/logo_white.png';
import { useAuth } from '../auth/AuthContext';
import { getDisplayName, getLastRunId, runIdFromPath, setLastRunId } from '../profile/preferences';
import Icon from './layout/Icon';
import { buildNavSections } from './layout/navigation';

function Sidebar({ pathname, onNavigate }: { pathname: string; onNavigate: () => void }) {
  const { user, signOut } = useAuth();
  const sections = buildNavSections(user ? getLastRunId(user.id) : null);
  const displayName = user ? getDisplayName(user.id) : null;

  return (
    <div className="on-dark flex h-full flex-col">
      <div className="flex items-center gap-3 px-5 pb-4 pt-6">
        <img src={logoWhite} alt="Desert Diamond" className="h-10 w-auto" />
        <div className="leading-tight">
          <p className="font-heading text-lg font-semibold text-white">DDI-Ai</p>
          <p className="text-xs text-white/70">Course Studio</p>
        </div>
      </div>

      <nav aria-label="Main" className="flex-1 overflow-y-auto px-3 pb-4">
        {sections.map((section) => (
          <div key={section.id}>
            <h2 id={`nav-${section.id}`} className="nav-heading font-sans">
              {section.title}
            </h2>
            <ul aria-labelledby={`nav-${section.id}`} className="space-y-1">
              {section.items.map((item) => {
                const active = item.isActive(pathname);
                return (
                  <li key={item.label}>
                    <Link
                      to={item.to}
                      onClick={onNavigate}
                      aria-current={active ? 'page' : undefined}
                      className="nav-link"
                    >
                      <Icon name={item.icon} className="h-5 w-5 shrink-0 text-white/70" />
                      <span>{item.label}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </nav>

      {user && (
        <div className="border-t border-white/10 px-5 py-4">
          <div className="flex items-center gap-3">
            <span
              aria-hidden="true"
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand-accent font-semibold text-brand-navy"
            >
              {(displayName || user.email).charAt(0).toUpperCase()}
            </span>
            <div className="min-w-0">
              <p className="sr-only">Signed in as</p>
              {displayName && <p className="truncate text-sm font-semibold text-white">{displayName}</p>}
              <p className="truncate text-sm text-white/80" title={user.email}>
                {user.email}
              </p>
              <span className="badge-on-dark mt-1 capitalize">{user.role}</span>
            </div>
          </div>
          <button type="button" onClick={signOut} className="btn-ghost mt-4 w-full">
            <Icon name="logout" className="h-4 w-4" />
            Sign out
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
  const toggleRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLDivElement>(null);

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
          'z-40 w-72 shrink-0 border-r border-white/10 bg-brand-night',
          // Mobile: off-canvas drawer, hidden (also from assistive tech) while closed.
          open ? 'fixed inset-y-0 left-0 block overflow-y-auto shadow-glow-blue' : 'hidden',
          // Desktop: always visible, sticky full-height column.
          'lg:sticky lg:top-0 lg:block lg:h-screen lg:bg-brand-night/70 lg:shadow-none lg:backdrop-blur',
        ].join(' ')}
      >
        <Sidebar pathname={pathname} onNavigate={() => close(false)} />
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <main id="main" tabIndex={-1} className="flex-1 px-3 py-4 focus:outline-none sm:px-6 sm:py-6 lg:px-10 lg:py-8">
          <div className="content-surface mx-auto max-w-6xl">
            <Outlet />
          </div>
        </main>
        <footer className="px-4 pb-6 text-center text-sm text-white/70">
          DDI-Ai Course Studio · Desert Diamond · Discovery and Pursuit
        </footer>
      </div>
    </div>
  );
}
