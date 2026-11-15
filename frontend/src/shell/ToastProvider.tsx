import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

/** How long a Toast message stays on screen, measured from when it appears (Req 7.8, 7.13). */
export const TOAST_DURATION_MS = 3200;

export interface ToastValue {
  /** Shows `message` as plain text. A message shown while another is up replaces it and restarts the timer. */
  show: (message: string) => void;
}

const noop: ToastValue = { show: () => undefined };
const ToastContext = createContext<ToastValue>(noop);

/**
 * Provides `show`. The polite live region is rendered at load, so screen readers announce each new
 * message once and keyboard focus stays where it was (Req 29.9).
 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [message, setMessage] = useState('');
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const show = useCallback((text: string) => {
    clearTimeout(timer.current);
    setMessage(text);
    timer.current = setTimeout(() => setMessage(''), TOAST_DURATION_MS);
  }, []);

  useEffect(() => () => clearTimeout(timer.current), []);

  const value = useMemo(() => ({ show }), [show]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div role="status" aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-50 max-w-sm">
        {message !== '' && (
          <p className="pointer-events-auto rounded-xl border border-line bg-toast-bg px-4 py-3 text-sm font-medium text-fg shadow-card transition-transform duration-200 motion-reduce:transition-none">
            {message}
          </p>
        )}
      </div>
    </ToastContext.Provider>
  );
}

/** The Toast `show` function for the nearest ToastProvider. */
export function useToast(): ToastValue {
  return useContext(ToastContext);
}
