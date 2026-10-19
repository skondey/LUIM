/**
 * Thin fetch wrapper for the DDI-Ai backend.
 * All paths are relative ("/api/..."); in dev the Vite proxy forwards them to FastAPI.
 *
 * Auth: the AuthProvider registers a token getter and a refresh handler. On a 401
 * the client calls the refresh handler once, then retries the request with the new
 * access token. Concurrent 401s share a single in-flight refresh.
 */

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

type TokenGetter = () => string | null;
/** Returns the new access token, or null when the session cannot be refreshed. */
type RefreshHandler = () => Promise<string | null>;

let getToken: TokenGetter = () => null;
let refreshHandler: RefreshHandler | null = null;
let inflightRefresh: Promise<string | null> | null = null;

export function setAuthTokenGetter(getter: TokenGetter): void {
  getToken = getter;
}

/** Current access token, for transports that cannot use headers (WebSocket query param). */
export function getAccessToken(): string | null {
  return getToken();
}

export function setRefreshHandler(handler: RefreshHandler | null): void {
  refreshHandler = handler;
}

function refreshOnce(): Promise<string | null> {
  if (!refreshHandler) return Promise.resolve(null);
  if (!inflightRefresh) {
    inflightRefresh = refreshHandler()
      .catch(() => null)
      .finally(() => {
        inflightRefresh = null;
      });
  }
  return inflightRefresh;
}

function extractMessage(status: number, body: unknown): string {
  if (body && typeof body === 'object' && 'detail' in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === 'string') return detail;
  }
  return `Request failed with status ${status}`;
}

export interface ApiFetchOptions extends RequestInit {
  /** Skip the Authorization header and refresh-on-401 (used by login/refresh calls). */
  skipAuth?: boolean;
}

async function send(path: string, init: RequestInit, token: string | null): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set('Accept', 'application/json');
  if (token) headers.set('Authorization', `Bearer ${token}`);
  // Let the browser set multipart boundaries for FormData bodies.
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  try {
    return await fetch(path, { ...init, headers });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new ApiError(0, 'Could not reach the server. Check that the backend is running.');
  }
}

export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const { skipAuth = false, ...init } = options;
  let response = await send(path, init, skipAuth ? null : getToken());

  if (response.status === 401 && !skipAuth) {
    const fresh = await refreshOnce();
    if (fresh) response = await send(path, init, fresh);
  }

  const text = await response.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }

  if (!response.ok) {
    throw new ApiError(response.status, extractMessage(response.status, body), body);
  }
  return body as T;
}
