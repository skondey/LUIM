import { useEffect, useRef, type RefObject } from 'react';

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * True when `el` is drawn on screen: neither it nor an ancestor has `display: none`, and it is not
 * `visibility: hidden` (visibility is inherited, so the computed value covers the ancestors too).
 * An element that is not drawn cannot take focus, so the trap must not pick it (Req 29.5, 30.4).
 */
function isRendered(el: HTMLElement): boolean {
  if (getComputedStyle(el).visibility === 'hidden') return false;
  for (let node: HTMLElement | null = el; node; node = node.parentElement) {
    if (getComputedStyle(node).display === 'none') return false;
  }
  return true;
}

/** Elements inside `root` that a keyboard user can reach, in document order. */
export function focusableWithin(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (el) => !el.closest('[inert]') && !el.closest('[hidden]') && isRendered(el),
  );
}

/**
 * Keeps keyboard focus inside `containerRef` while `active` is true (Req 7.9, 30.4, 30.5).
 *
 * - On activation, focus moves to the first focusable element inside the container, or to the
 *   container itself when it has none.
 * - Tab and Shift+Tab wrap between the first and last focusable element.
 * - Escape calls `onEscape`.
 * - On deactivation, focus returns to the element that had it when the trap started (Req 7.15).
 */
export function useFocusTrap(
  containerRef: RefObject<HTMLElement>,
  active: boolean,
  onEscape?: () => void,
): void {
  const escapeRef = useRef(onEscape);
  useEffect(() => {
    escapeRef.current = onEscape;
  }, [onEscape]);

  useEffect(() => {
    if (!active) return;
    const container = containerRef.current;
    if (!container) return;

    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (!container.hasAttribute('tabindex')) container.tabIndex = -1;
    (focusableWithin(container)[0] ?? container).focus();

    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        escapeRef.current?.();
        return;
      }
      if (event.key !== 'Tab') return;
      const items = focusableWithin(container);
      if (items.length === 0) {
        event.preventDefault();
        container.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const current = document.activeElement;
      const outside = !(current instanceof Node) || !container.contains(current);
      if (event.shiftKey) {
        if (outside || current === first) {
          event.preventDefault();
          last.focus();
        }
      } else if (outside || current === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      if (opener && opener.isConnected) opener.focus();
    };
  }, [active, containerRef]);
}
