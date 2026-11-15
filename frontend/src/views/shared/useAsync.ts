import { useCallback, useEffect, useRef, useState } from 'react';

export type AsyncState<T> = { status: 'loading' } | { status: 'ready'; value: T } | { status: 'error'; error: unknown };

export type AsyncResult<T> = AsyncState<T> & {
  /** Runs the loader again. */
  retry: () => void;
  /** Changes the loaded value in place, for example after a save. Ignored while loading or after an error. */
  update: (change: (value: T) => T) => void;
};

/**
 * Loads a value for `key` and keeps the result in the view. A change of `key`, or `retry`, runs
 * the loader again. A result that arrives after the key changed or the view unmounted is dropped.
 * Each panel of a view calls this on its own, so one failed panel shows its own error and retry.
 */
export function useAsync<T>(key: string, load: () => Promise<T>): AsyncResult<T> {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<AsyncState<T>>({ status: 'loading' });
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    let active = true;
    setState({ status: 'loading' });
    loadRef.current().then(
      (value) => {
        if (active) setState({ status: 'ready', value });
      },
      (error: unknown) => {
        if (active) setState({ status: 'error', error });
      },
    );
    return () => {
      active = false;
    };
  }, [key, attempt]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  const update = useCallback(
    (change: (value: T) => T) =>
      setState((prev) => (prev.status === 'ready' ? { status: 'ready', value: change(prev.value) } : prev)),
    [],
  );

  return { ...state, retry, update };
}

/** The HTTP status of a rejected API call, or `null` when the error carries none. */
export function statusOf(error: unknown): number | null {
  if (typeof error === 'object' && error !== null && 'status' in error) {
    const status = (error as { status: unknown }).status;
    return typeof status === 'number' ? status : null;
  }
  return null;
}
