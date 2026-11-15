import type { RefObject } from 'react';
import Icon from '../components/layout/Icon';
import EnvironmentBadge from './EnvironmentBadge';
import NotificationsPanel from './NotificationsPanel';
import SearchBox from './SearchBox';
import { SIDEBAR_ID } from './Sidebar';
import { initials } from './identity';
import { useShell } from './shellContext';

export interface HeaderProps {
  menuOpen: boolean;
  menuToggleRef: RefObject<HTMLButtonElement>;
  onToggleMenu: () => void;
}

/**
 * The Header banner: the drawer toggle (650 px and narrower), Search_Box, Environment_Badge,
 * Notifications_Button and the avatar initials (Req 7.2, 20.4, 30.4).
 */
export default function Header({ menuOpen, menuToggleRef, onToggleMenu }: HeaderProps) {
  const { displayName, environment } = useShell();
  return (
    <header className="flex h-[65px] shrink-0 items-center gap-3 border-b border-line bg-panel px-4 tablet:h-[82px] tablet:px-6">
      <button
        ref={menuToggleRef}
        type="button"
        onClick={onToggleMenu}
        aria-expanded={menuOpen}
        aria-controls={SIDEBAR_ID}
        aria-label={menuOpen ? 'Close navigation' : 'Open navigation'}
        className="btn-secondary px-3 tablet:hidden"
      >
        <Icon name={menuOpen ? 'close' : 'menu'} className="h-4 w-4" />
      </button>
      <SearchBox />
      <EnvironmentBadge environment={environment} />
      <NotificationsPanel />
      <span
        aria-hidden="true"
        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent-gradient text-sm font-semibold text-on-accent"
      >
        {initials(displayName)}
      </span>
    </header>
  );
}
