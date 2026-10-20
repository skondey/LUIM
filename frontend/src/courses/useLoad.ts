import { useEffect, useRef, useState } from 'react';
import { ApiError } from '../api/client';
import { InvalidCourseFileError } from './labApi';

export type Load<T> =
  | { state: 'idle' }
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; value: T };

export function loadErrorText(err: unknown, fallback: string): string {
  return err instanceof ApiError || err instanceof InvalidCourseFileError ? err.message : fallback;
}

/**
 * Runs `loader` whenever `key` changes (null = idle). The latest loader is kept in a ref,
 * so callers can pass an inline closure; requests are aborted on change/unmount.
 */
export function useLoad<T>(key: string | null, loader: (signal: AbortSignal) => Promise<T>, fallback = 'File could not be loaded.'): Load<T> {
  const [load, setLoad] = useState<Load<T>>(key ? { state: 'loading' } : { state: 'idle' });
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  useEffect(() => {
    if (key === null) {
      setLoad({ state: 'idle' });
      return;
    }
    const controller = new AbortController();
    setLoad({ state: 'loading' });
    loaderRef
      .current(controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setLoad({ state: 'ready', value });
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setLoad({ state: 'error', message: loadErrorText(err, fallback) });
      });
    return () => controller.abort();
  }, [key, fallback]);

  return load;
}
