import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import Icon from '../components/layout/Icon';
import { getNotifications, type NotificationStatus, type NotificationsResponse } from '../learning/api';

export const NOTIFICATIONS_PANEL_ID = 'notifications-panel';

const STATUS_LABEL: Record<NotificationStatus, string> = {
  awaiting_approval: 'Awaiting approval',
  completed: 'Completed',
  failed: 'Failed',
};

type Loaded =
  | { status: 'loading' }
  | { status: 'ready'; runs: NotificationsResponse['runs'] }
  | { status: 'error' };

function formatWhen(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

/**
 * Notifications_Button and its panel (Req 20.5, 20.6, 20.9, 20.10). The panel loads each time it
 * opens. Escape or a second press closes it and returns focus to the button.
 */
export default function NotificationsPanel() {
  const [open, setOpen] = useState(false);
  const [loaded, setLoaded] = useState<Loaded>({ status: 'loading' });
  const buttonRef = useRef<HTMLButtonElement>(null);
  const requestRef = useRef(0);

  const load = useCallback(() => {
    const request = ++requestRef.current;
    setLoaded({ status: 'loading' });
    getNotifications().then(
      (body) => {
        if (request === requestRef.current) setLoaded({ status: 'ready', runs: body.runs });
      },
      () => {
        if (request === requestRef.current) setLoaded({ status: 'error' });
      },
    );
  }, []);

  const close = useCallback((restoreFocus: boolean) => {
    setOpen(false);
    if (restoreFocus) buttonRef.current?.focus();
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close(true);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, close]);

  // A response that arrives after unmount is ignored.
  useEffect(
    () => () => {
      requestRef.current += 1;
    },
    [],
  );

  const toggle = () => {
    if (open) {
      close(true);
      return;
    }
    setOpen(true);
    load();
  };

  return (
    <div className="relative hidden tablet:block">
      <button
        ref={buttonRef}
        type="button"
        onClick={toggle}
        aria-label="Notifications"
        aria-expanded={open}
        aria-controls={NOTIFICATIONS_PANEL_ID}
        className="btn-secondary px-3"
      >
        <Icon name="bell" className="h-4 w-4" />
      </button>
      <div
        id={NOTIFICATIONS_PANEL_ID}
        role="region"
        aria-label="Notifications"
        hidden={!open}
        className="absolute right-0 top-full z-40 mt-2 w-80 max-w-[90vw] rounded-2xl border border-line bg-panel p-4 shadow-card"
      >
        {open && <PanelBody loaded={loaded} onRetry={load} onNavigate={() => close(false)} />}
      </div>
    </div>
  );
}

function PanelBody({
  loaded,
  onRetry,
  onNavigate,
}: {
  loaded: Loaded;
  onRetry: () => void;
  onNavigate: () => void;
}) {
  if (loaded.status === 'loading') {
    return <p role="status" className="text-sm text-muted">Loading notifications…</p>;
  }
  if (loaded.status === 'error') {
    return (
      <div className="space-y-3">
        <p role="alert" className="text-sm text-danger">
          Notifications could not be loaded.
        </p>
        <button type="button" onClick={onRetry} className="btn-secondary">
          Try again
        </button>
      </div>
    );
  }
  if (loaded.runs.length === 0) {
    return <p className="text-sm text-fg">You&apos;re all caught up.</p>;
  }
  return (
    <ul className="space-y-3">
      {loaded.runs.map((run) => (
        <li key={run.id} className="border-b border-line pb-2 last:border-b-0">
          <Link
            to={`/runs/${encodeURIComponent(run.id)}`}
            onClick={onNavigate}
            className="text-sm font-semibold text-accent underline"
          >
            {STATUS_LABEL[run.status]}
          </Link>
          <time dateTime={run.changed_at} className="block text-xs text-muted">
            {formatWhen(run.changed_at)}
          </time>
        </li>
      ))}
    </ul>
  );
}
