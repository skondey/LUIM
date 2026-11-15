import { Link } from 'react-router-dom';
import { initials } from './identity';
import { useShell } from './shellContext';

/** The Sidebar profile button. It opens Settings at `/settings` (Req 7.7). */
export default function ProfileButton({ collapsed }: { collapsed: boolean }) {
  const { displayName, email } = useShell();
  return (
    <Link
      to="/settings"
      aria-label={collapsed ? `Profile and settings for ${displayName}` : undefined}
      className="mx-3 mb-4 flex items-center gap-3 rounded-xl border border-transparent p-2 text-fg hover:border-line hover:bg-hover"
    >
      <span
        aria-hidden="true"
        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent-gradient text-sm font-semibold text-on-accent"
      >
        {initials(displayName)}
      </span>
      {!collapsed && (
        <span className="min-w-0">
          <span className="block truncate text-sm font-semibold text-fg">{displayName}</span>
          <span className="block truncate text-xs text-muted">{email}</span>
        </span>
      )}
    </Link>
  );
}
