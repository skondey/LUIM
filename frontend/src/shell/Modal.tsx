import { useEffect, useId, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import Icon from '../components/layout/Icon';
import { useFocusTrap } from './useFocusTrap';

export interface ModalProps {
  open: boolean;
  title: string;
  /** Called on Escape and on the close control. The caller decides whether unsaved input is kept. */
  onClose: () => void;
  children: ReactNode;
}

/**
 * A dialog rendered in a portal (Req 7.9, 7.14, 7.15). While it is open, every other child of
 * `<body>` is `inert`, Tab stays inside the dialog, focus moves to the first control, and closing
 * returns focus to the element that opened it.
 */
export default function Modal({ open, title, onClose, children }: ModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const titleId = useId();
  // Declared before the focus trap: React runs effect cleanups in declaration order, so the page is
  // made interactive again before the trap returns focus to the opener. A browser ignores focus() on
  // an element inside an inert subtree, so the opener must not be inert at that point.
  useEffect(() => {
    if (!open) return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    // The overlay is the body child that holds the dialog. Every other body child becomes inert.
    let overlay: HTMLElement = dialog;
    while (overlay.parentElement && overlay.parentElement !== document.body) overlay = overlay.parentElement;
    const made: Element[] = [];
    for (const child of Array.from(document.body.children)) {
      if (child === overlay || child.hasAttribute('inert')) continue;
      child.setAttribute('inert', '');
      made.push(child);
    }
    return () => {
      for (const child of made) child.removeAttribute('inert');
    };
  }, [open]);
  useFocusTrap(dialogRef, open, onClose);

  if (!open) return null;

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-bg/70 p-4">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="max-h-full w-full max-w-lg overflow-y-auto rounded-3xl border border-line bg-panel p-6 shadow-card focus:outline-none"
      >
        <div className="flex items-start justify-between gap-4">
          <h2 id={titleId} className="font-heading text-xl font-semibold text-fg">
            {title}
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label={`Close ${title}`}
            className="btn-secondary px-3"
          >
            <Icon name="close" className="h-4 w-4" />
          </button>
        </div>
        <div className="mt-4">{children}</div>
      </div>
    </div>,
    document.body,
  );
}
