import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { Outlet, useLocation } from 'react-router-dom';
import { useAuth, type AuthUser } from '../auth/AuthContext';
import RequireAccess from '../auth/RequireAccess';
import { useDocumentTitle } from '../branding/useDocumentTitle';
import { getDisplayName } from '../profile/preferences';
import { SIDEBAR_COLLAPSED_KEY } from '../storage/keys';
import CourseAccessDenied from '../views/course-outline/CourseAccessDenied';
import { courseRouteSlug, isLessonRoute } from '../views/shared/paths';
import { startDisplayNameSync } from './displayNameSync';
import Footer from './Footer';
import Header from './Header';
import { resolveDisplayName } from './identity';
import { activeItem, buildNavSections, visibleSections } from './navigation';
import Sidebar from './Sidebar';
import { fetchShell, type ShellBody } from './shellData';
import { ShellContext, type ShellValue } from './shellContext';
import { useFocusTrap } from './useFocusTrap';
import { useMediaQuery } from './useMediaQuery';

/** Desktop rail breakpoint: the collapse toggle and the 80 px rail (Req 7.1, 30.1). */
export const DESKTOP_QUERY = '(min-width: 1201px)';
/** Drawer breakpoint: at 650 px and narrower the Sidebar is an off-canvas drawer (Req 30.4). */
export const DRAWER_QUERY = '(max-width: 650px)';

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
  } catch {
    return false;
  }
}

function writeCollapsed(collapsed: boolean): void {
  try {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? '1' : '0');
  } catch {
    // Storage is unavailable. The choice is not remembered.
  }
}

/**
 * Layout route for every signed-in page. Without a signed-in user it renders only the access gate,
 * which sends the visitor to sign-in (Req 8.7). With a user it renders the full shell around the
 * page. `RequireAccess` sits inside the shell around `<Outlet />`, so a denied page keeps the Sidebar
 * (Req 8.10).
 */
export default function DashboardShell({ children }: { children?: ReactNode } = {}) {
  const { user, initializing } = useAuth();
  if (initializing || user === null) {
    return <RequireAccess>{children ?? <Outlet />}</RequireAccess>;
  }
  return <SignedInShell user={user}>{children}</SignedInShell>;
}

interface ShellData {
  status: ShellValue['status'];
  displayName: string;
  displayNameStored: boolean;
  environment: string | null;
  allowed: readonly string[];
  latestRunId: string | null;
  /** Shows a Display_Name the server has just stored. */
  renameDisplayName: (name: string) => void;
}

/**
 * Loads `/api/me/shell` for `user` and uploads the browser's Display_Name once when the server has
 * none (Req 6.7, 6.10). A failed load keeps the Studio and Admin items hidden (Req 8.5).
 */
function useShellData(user: AuthUser): ShellData {
  const userId = user.id;
  const [loaded, setLoaded] = useState<{ userId: string; body: ShellBody | null } | null>(null);
  const [saved, setSaved] = useState<{ userId: string; name: string } | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchShell().then(
      (body) => {
        if (!cancelled) setLoaded({ userId, body });
      },
      () => {
        if (!cancelled) setLoaded({ userId, body: null });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [userId]);

  const current = loaded !== null && loaded.userId === userId ? loaded : null;

  useEffect(() => {
    if (current === null || current.body === null) return;
    const pending = startDisplayNameSync({
      userId,
      storedOnServer: current.body.display_name_stored,
      localName: getDisplayName(userId),
    });
    if (pending !== null) {
      void pending.then((result) => {
        if (result.ok) setSaved({ userId, name: result.name });
      });
    }
  }, [current, userId]);

  const body = current?.body ?? null;
  const savedHere = saved !== null && saved.userId === userId ? saved : null;
  const stored = savedHere !== null || (body?.display_name_stored ?? false);
  const serverName = savedHere?.name ?? body?.display_name ?? null;
  const localName = getDisplayName(userId);
  const displayName = resolveDisplayName({ serverName, stored, localName, email: user.email });
  const renameDisplayName = useCallback((name: string) => setSaved({ userId, name }), [userId]);

  return useMemo<ShellData>(
    () => ({
      status: current === null ? 'loading' : body === null ? 'error' : 'ready',
      displayName,
      displayNameStored: stored,
      environment: body?.environment ?? null,
      allowed: body?.nav.allowed ?? [],
      latestRunId: body?.latest_run_id ?? null,
      renameDisplayName,
    }),
    [current, body, displayName, stored, renameDisplayName],
  );
}

function SignedInShell({ user, children }: { user: AuthUser; children?: ReactNode }) {
  const { pathname } = useLocation();
  const data = useShellData(user);
  // Course pages render their own purchase prompt or "course not found" for a refused check (Req 13.6, 13.8).
  // A lesson page decides for itself, because a Preview_Lesson opens without an Entitlement (Req 14.11).
  const courseSlug = courseRouteSlug(pathname);
  const lessonPage = isLessonRoute(pathname);

  const sections = useMemo(
    () => visibleSections(buildNavSections(data.latestRunId), data.allowed),
    [data.latestRunId, data.allowed],
  );
  const current = activeItem(pathname, sections);
  const currentLabel = sections.flatMap((section) => section.items).find((item) => item.id === current)?.label;
  useDocumentTitle(currentLabel ?? null);

  // The page to render: the route's children when given (for example the Explore view at /catalogue), else the matched route.
  const page = children ?? <Outlet />;
  const isDesktop = useMediaQuery(DESKTOP_QUERY);
  const isDrawer = useMediaQuery(DRAWER_QUERY);
  const [collapsedPref, setCollapsedPref] = useState(readCollapsed);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const collapsed = collapsedPref && isDesktop;
  const drawerActive = isDrawer && drawerOpen;

  const sidebarRef = useRef<HTMLDivElement>(null);
  const menuToggleRef = useRef<HTMLButtonElement>(null);
  const mainRef = useRef<HTMLElement>(null);

  useEffect(() => writeCollapsed(collapsedPref), [collapsedPref]);

  // Navigation closes the drawer (Req 30.5).
  useEffect(() => setDrawerOpen(false), [pathname]);
  // Widening past 650 px closes the drawer (Req 30.5).
  useEffect(() => {
    if (!isDrawer) setDrawerOpen(false);
  }, [isDrawer]);

  const closeDrawer = useCallback((restoreFocus: boolean) => {
    setDrawerOpen(false);
    if (restoreFocus) menuToggleRef.current?.focus();
  }, []);

  // While the drawer is open, focus stays inside it. Escape closes it and returns focus to the toggle.
  useFocusTrap(sidebarRef, drawerActive, () => closeDrawer(true));

  const value = useMemo<ShellValue>(
    () => ({
      status: data.status,
      email: user.email,
      displayName: data.displayName,
      displayNameStored: data.displayNameStored,
      environment: data.environment,
      allowed: data.allowed,
      latestRunId: data.latestRunId,
      renameDisplayName: data.renameDisplayName,
    }),
    [data, user.email],
  );

  const skipToMain = (event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    mainRef.current?.focus();
  };

  return (
    <ShellContext.Provider value={value}>
      <div className="app-shell flex min-h-screen">
        <a
          href="#main"
          onClick={skipToMain}
          className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-xl focus:bg-accent focus:px-4 focus:py-2 focus:font-semibold focus:text-on-accent"
        >
          Skip to main content
        </a>

        <Sidebar
          containerRef={sidebarRef}
          collapsed={collapsed}
          mobile={isDrawer}
          drawerOpen={drawerOpen}
          onToggleCollapsed={() => setCollapsedPref((value) => !value)}
          onNavigate={() => closeDrawer(false)}
        />

        {drawerActive && (
          <div
            aria-hidden="true"
            onClick={() => closeDrawer(true)}
            className="fixed inset-0 z-30 bg-bg/70 tablet:hidden"
          />
        )}

        <div className="flex min-w-0 flex-1 flex-col">
          <Header
            menuOpen={drawerOpen}
            menuToggleRef={menuToggleRef}
            onToggleMenu={() => (drawerOpen ? closeDrawer(true) : setDrawerOpen(true))}
          />
          <main
            id="main"
            ref={mainRef}
            tabIndex={-1}
            className="flex-1 px-3 py-4 focus:outline-none tablet:px-6 tablet:py-6 desktop:px-8"
          >
            <div className="content-surface mx-auto max-w-6xl">
              <RequireAccess
                onDenied={
                  courseSlug === null
                    ? undefined
                    : ({ redirect }) =>
                        lessonPage ? page : <CourseAccessDenied slug={courseSlug} redirect={redirect} />
                }
              >
                {page}
              </RequireAccess>
            </div>
          </main>
          <Footer />
        </div>
      </div>
    </ShellContext.Provider>
  );
}
