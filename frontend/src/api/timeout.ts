/**
 * Request timeouts for the browser API clients. A request that does not settle within the limit
 * is aborted through its `AbortSignal` and rejected with `ApiError` code `request_timeout`, even
 * when the underlying call ignores the signal.
 */
import { ApiError } from './client';

/** Limit for reads (GET). */
export const READ_TIMEOUT_MS = 5_000;
/** Limit for writes (PUT, POST, PATCH, DELETE). */
export const WRITE_TIMEOUT_MS = 10_000;
export const REQUEST_TIMEOUT_CODE = 'request_timeout';

/** Runs `run` with an `AbortSignal` that fires after `ms` milliseconds. */
export async function withTimeout<T>(ms: number, run: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      const message = 'The request timed out. Try again.';
      reject(new ApiError(0, message, { error: REQUEST_TIMEOUT_CODE, message }));
    }, ms);
  });
  try {
    return await Promise.race([run(controller.signal), timeout]);
  } finally {
    clearTimeout(timer);
  }
}
