import { useEffect, useMemo, type RefObject } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { BrandImage } from '../branding/BrandImage';
import { useBranding } from '../branding/brandingContext';
import { Wordmark } from '../branding/Wordmark';
import Icon from '../components/layout/Icon';
import MenuIcon from '../components/layout/menuIcons/MenuIcon';
import PromoCard from './PromoCard';
import ProfileButton from './ProfileButton';
import { textValue } from './identity';
import { activeItem, buildNavSections, visibleSections, type NavSection } from './navigation';
import { useShell } from './shellContext';

export const SIDEBAR_ID = 'app-sidebar';
export const SIDEBAR_NAV_ID = 'sidebar-nav';

export interface SidebarProps {
  containerRef: RefObject<HTMLDivElement>;
  /** The desktop rail (80 px, labels hidden). Only ever true at 1201 px and wider. */
  collapsed: boolean;
  /** At 650 px and narrower the Sidebar is a drawer. */
  mobile: boolean;
  drawerOpen: boolean;
  onToggleCollapsed: () => void;
  onNavigate: () => void;
}

/**
 * The Sidebar: Brand_Mark, Wordmark and Workspace_Label, the navigation sections, the Promo_Card and
 * the Profile_Button (Req 7.1, 8.1-8.9). Widths follow the breakpoints of Req 30. At 650 px and
 * narrower a closed drawer is `inert` and hidden from assistive technology (Req 30.6).
 */
export default function Sidebar({
  containerRef,
  collapsed,
  mobile,
  drawerOpen,
  onToggleCollapsed,
  onNavigate,
}: SidebarProps) {
  const { values } = useBranding();
  const { allowed, latestRunId } = useShell();
  const { pathname } = useLocation();
  const sections = useMemo(
    () => visibleSections(buildNavSections(latestRunId), allowed),
    [latestRunId, allowed],
  );
  const current = activeItem(pathname, sections);
  const hidden = mobile && !drawerOpen;
  const workspaceLabel = textValue(values, 'workspace_label');

  // `inert` is set through the DOM, because the React 18 typings do not declare the attribute.
  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;
    element.toggleAttribute('inert', hidden);
  }, [containerRef, hidden]);

  const widthClasses = collapsed
    ? 'desktop:w-20'
    : 'desktop:w-[226px]';

  return (
    <div
      ref={containerRef}
      id={SIDEBAR_ID}
      aria-hidden={hidden ? true : undefined}
      className={[
        // The whole Sidebar scrolls when the navigation, Promo_Card and Profile_Button do not fit (200 % text size).
        // The navigation keeps its full height, so no item is clipped beneath the Promo_Card.
        'z-40 flex h-screen w-[226px] shrink-0 flex-col overflow-y-auto overflow-x-hidden border-r border-line bg-chrome text-fg',
        'fixed inset-y-0 left-0 transition-transform duration-200 motion-reduce:transition-none',
        drawerOpen ? 'translate-x-0' : '-translate-x-full',
        'tablet:sticky tablet:top-0 tablet:bottom-auto tablet:left-auto tablet:translate-x-0 tablet:w-[195px]',
        widthClasses,
      ].join(' ')}
    >
      <div className={['flex items-center gap-3 pb-2 pt-5', collapsed ? 'justify-center px-2' : 'px-4'].join(' ')}>
        <span aria-hidden="true" className="flex shrink-0 items-center">
          <BrandImage field="brand_mark" surface="background" className="h-9 w-9 object-contain" />
        </span>
        {!collapsed && (
          <div className="min-w-0">
            <Wordmark className="block truncate text-lg font-semibold text-fg" />
            {workspaceLabel && <p className="truncate text-xs text-muted">{workspaceLabel}</p>}
          </div>
        )}
      </div>

      <div className={['hidden desktop:flex', collapsed ? 'justify-center' : 'justify-end', 'px-3'].join(' ')}>
        <button
          type="button"
          onClick={onToggleCollapsed}
          aria-expanded={!collapsed}
          aria-controls={SIDEBAR_NAV_ID}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          className="btn-secondary px-2 py-1"
        >
          <Icon name={collapsed ? 'chevron-right' : 'chevron-left'} className="h-4 w-4" />
        </button>
      </div>

      <nav id={SIDEBAR_NAV_ID} aria-label="Main navigation" className="flex-1 px-3 py-3">
        {sections.map((section) => (
          <SidebarSection
            key={section.id}
            section={section}
            currentId={current}
            collapsed={collapsed}
            onNavigate={onNavigate}
          />
        ))}
      </nav>

      <PromoCard collapsed={collapsed} />
      <ProfileButton collapsed={collapsed} />
    </div>
  );
}

function SidebarSection({
  section,
  currentId,
  collapsed,
  onNavigate,
}: {
  section: NavSection;
  currentId: string | null;
  collapsed: boolean;
  onNavigate: () => void;
}) {
  const headingId = `nav-section-${section.id}`;
  // The Menu section has no visible heading. The other sections keep their titles.
  const headingClass = collapsed || section.id === 'menu' ? 'sr-only' : 'px-3 pb-1 pt-4 text-xs font-semibold uppercase tracking-[0.18em] text-muted';
  return (
    <div className="space-y-1">
      <h2 id={headingId} className={headingClass}>
        {section.title}
      </h2>
      <ul aria-labelledby={headingId} className="space-y-1">
        {section.items.map((item) => {
          const active = item.id === currentId;
          return (
            <li key={item.id}>
              <Link
                to={item.to}
                onClick={onNavigate}
                aria-current={active ? 'page' : undefined}
                aria-label={collapsed ? item.label : undefined}
                title={collapsed ? item.label : undefined}
                className={[
                  'flex items-center gap-3 rounded-xl border px-3 py-2 text-sm transition motion-reduce:transition-none',
                  collapsed ? 'justify-center px-2' : '',
                  active
                    ? 'border-active-border bg-gradient-to-br from-active-from to-active-to font-semibold text-active-text'
                    : 'border-transparent text-nav-text hover:bg-hover hover:text-fg',
                ].join(' ')}
              >
                <MenuIcon id={item.id} className="shrink-0" />
                {!collapsed && <span>{item.label}</span>}
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
