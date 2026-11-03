import { forwardRef } from 'react';

/**
 * Fixed-position button that opens and closes the help assistant panel (Req 24.1, 24.2).
 * It stays in the same bottom-right spot on every page and while the page scrolls.
 */

export interface LauncherProps {
  /** True while the panel is shown (open and not minimised). */
  expanded: boolean;
  /** id of the panel element this button controls. */
  controls: string;
  onClick: () => void;
}

const Launcher = forwardRef<HTMLButtonElement, LauncherProps>(function Launcher({ expanded, controls, onClick }, ref) {
  return (
    <button
      ref={ref}
      type="button"
      onClick={onClick}
      aria-label={expanded ? 'Close help assistant' : 'Open help assistant'}
      aria-expanded={expanded}
      aria-controls={controls}
      className="fixed bottom-4 right-4 z-40 inline-flex h-14 w-14 items-center justify-center rounded-full bg-brand-navy text-white shadow-lg transition hover:bg-brand-blue focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-brand-gold focus-visible:ring-offset-2 motion-reduce:transition-none"
    >
      {expanded ? (
        <svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth={2}>
          <path strokeLinecap="round" d="M6 6l12 12M18 6L6 18" />
        </svg>
      ) : (
        <svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth={2}>
          <path
            strokeLinejoin="round"
            d="M4 5h16v11H9l-5 4V5z"
          />
          <path strokeLinecap="round" d="M8 9h8M8 12h5" />
        </svg>
      )}
    </button>
  );
});

export default Launcher;
