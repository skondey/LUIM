/**
 * Fetch wrapper for the LUIM backend.
 * All paths are relative ("/api/..."); in dev the Vite proxy forwards them to FastAPI.
 *
 * Session model (luim/api/routers/auth.py, luim/security/csrf.py):
 * - The refresh token lives only in the HttpOnly `__Host-ddi_rt` cookie, so every
 *   request is sent with `credentials: "include"`.
 * - The access token is held in a module-level variable (never Web Storage) and
 *   sent as `Authorization: Bearer`.
 * - State-changing requests (POST/PUT/PATCH/DELETE) echo the `__Host-ddi_csrf`
 *   cookie in the `X-CSRF-Token` header.
 * - On a 401 the client calls `POST /api/auth/refresh` once (concurrent 401s share
 *   it), stores the new access token and retries the request once. When refresh
 *   fails the token is cleared and `onSessionExpired` listeners are notified.
 */
import { apiUrl } from './origin';

export const CSRF_COOKIE = '__Host-ddi_csrf';
export const CSRF_HEADER = 'X-CSRF-Token';
export const REFRESH_PATH = '/api/auth/refresh';

/** Auth endpoints whose 401 means "bad credentials", not "expired access token". */
const NO_REFRESH_PATHS = new Set(['/api/auth/sign-in', REFRESH_PATH, '/api/auth/mfa/challenge']);
const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export interface FieldError {
  name: string;
  rule: string;
}

/**
 * An error response. Understands both the platform envelope
 * `{"error", "message", "fields"?, "plan"?, "retry_after_s"?}` (luim/security/errors.py)
 * and the legacy `{"detail": string | object, "error"?, "request_id"?}` shape.
 */
export class ApiError extends Error {
  readonly status: number;
  /** Machine-readable code (e.g. `invalid_input`, `payment_required`); `network_error` for status 0. */
  readonly code: string;
  readonly fields?: FieldError[];
  /** Plan id from a 402 response. */
  readonly planRef?: string;
  /** Seconds to wait, from `retry_after_s` or the `Retry-After` header. */
  readonly retryAfter?: number;
  readonly requestId?: string;
  /** The raw response body. */
  readonly detail: unknown;

  constructor(status: number, message: string, body?: unknown, retryAfterHeader?: string | null) {
    const parsed = parseErrorBody(status, body);
    super(parsed.message ?? message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = body;
    this.code = parsed.code ?? (status === 0 ? 'network_error' : `http_${status}`);
    if (parsed.fields) this.fields = parsed.fields;
    if (parsed.planRef) this.planRef = parsed.planRef;
    if (parsed.requestId) this.requestId = parsed.requestId;
    const retry = parsed.retryAfter ?? parseSeconds(retryAfterHeader);
    if (retry !== undefined) this.retryAfter = retry;
  }
}

interface ParsedError {
  code?: string;
  message?: string;
  fields?: FieldError[];
  planRef?: string;
  retryAfter?: number;
  requestId?: string;
}

function str(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value : undefined;
}

function parseSeconds(value: unknown): number | undefined {
  if (typeof value === 'number' && Number.isFinite(value) && value >= 0) return Math.ceil(value);
  if (typeof value === 'string' && /^\d+$/.test(value.trim())) return Number(value.trim());
  return undefined;
}

function parseFields(value: unknown): FieldError[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const out: FieldError[] = [];
  for (const item of value) {
    if (item && typeof item === 'object') {
      const { name, rule } = item as Record<string, unknown>;
      if (typeof name === 'string' && typeof rule === 'string') out.push({ name, rule });
    }
  }
  return out;
}

function parseErrorBody(status: number, body: unknown): ParsedError {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return {};
  }
  const b = body as Record<string, unknown>;
  const out: ParsedError = {
    code: str(b.error),
    message: str(b.message),
    fields: parseFields(b.fields),
    planRef: str(b.plan),
    retryAfter: parseSeconds(b.retry_after_s),
    requestId: str(b.request_id),
  };
  if ('detail' in b) {
    const detail = b.detail;
    if (typeof detail === 'string') {
      out.message ??= str(detail);
    } else if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
      // Legacy object detail: may itself carry the envelope keys.
      const nested = parseErrorBody(status, detail);
      out.code ??= nested.code;
      out.message ??= nested.message;
      out.fields ??= nested.fields;
      out.planRef ??= nested.planRef;
      out.retryAfter ??= nested.retryAfter;
    }
  }
  return out;
}

// ------------------------------------------------------------ access token

let accessToken: string | null = null;

export function setAccessToken(token: string | null): void {
  accessToken = token || null;
}

/** Current access token (also used by transports that cannot set headers, e.g. WebSocket). */
export function getAccessToken(): string | null {
  return accessToken;
}

// ------------------------------------------------------------ session expiry

type Listener = () => void;
const expiryListeners = new Set<Listener>();

/** Subscribe to "the session could not be refreshed"; returns an unsubscribe function. */
export function onSessionExpired(cb: Listener): () => void {
  expiryListeners.add(cb);
  return () => {
    expiryListeners.delete(cb);
  };
}

function emitSessionExpired(): void {
  for (const cb of [...expiryListeners]) {
    try {
      cb();
    } catch {
      // A failing listener must not stop the others.
    }
  }
}

// ------------------------------------------------------------ CSRF

export function readCsrfToken(): string | null {
  if (typeof document === 'undefined' || !document.cookie) return null;
  for (const part of document.cookie.split(';')) {
    const eq = part.indexOf('=');
    if (eq < 0) continue;
    if (part.slice(0, eq).trim() === CSRF_COOKIE) {
      const value = part.slice(eq + 1).trim();
      try {
        return decodeURIComponent(value) || null;
      } catch {
        return value || null;
      }
    }
  }
  return null;
}

// ------------------------------------------------------------ refresh

let inflightRefresh: Promise<string | null> | null = null;

/** `POST /api/auth/refresh` with the cookie; the new access token, or null. */
async function requestRefresh(): Promise<string | null> {
  const response = await send(REFRESH_PATH, { method: 'POST' }, null);
  if (!response.ok) return null;
  const body = (await readBody(response)) as { access_token?: unknown } | null;
  return body && typeof body.access_token === 'string' && body.access_token ? body.access_token : null;
}

/** One shared refresh for all concurrent callers. Clears the token and emits expiry on failure. */
export function refreshAccessToken(): Promise<string | null> {
  if (!inflightRefresh) {
    inflightRefresh = requestRefresh()
      .catch(() => null)
      .then((token) => {
        if (token) {
          setAccessToken(token);
        } else {
          setAccessToken(null);
          emitSessionExpired();
        }
        return token;
      })
      .finally(() => {
        inflightRefresh = null;
      });
  }
  return inflightRefresh;
}

// ------------------------------------------------------------ fetch

export interface ApiFetchOptions extends RequestInit {
  /** Skip the Authorization header and refresh-on-401 (used by sign-in style calls). */
  skipAuth?: boolean;
}

function pathOf(path: string): string {
  const q = path.search(/[?#]/);
  return q < 0 ? path : path.slice(0, q);
}

async function send(path: string, init: RequestInit, token: string | null): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set('Accept', 'application/json');
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const method = (init.method ?? 'GET').toUpperCase();
  if (UNSAFE_METHODS.has(method)) {
    const csrf = readCsrfToken();
    if (csrf) headers.set(CSRF_HEADER, csrf);
  }
  // Let the browser set multipart boundaries for FormData bodies.
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  try {
    // Production API requests resolve against the configured backend. Keep
    // non-API paths usable for the client's transport-level test doubles.
    const url = path.startsWith('/api/') ? apiUrl(path) : path;
    return await fetch(url, { ...init, headers, credentials: 'include' });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new ApiError(0, 'Could not reach the server. Check that the backend is running.');
  }
}

async function readBody(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function retryAfterHeader(response: Response): string | null {
  return response.headers && typeof response.headers.get === 'function' ? response.headers.get('Retry-After') : null;
}

export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const { skipAuth = false, ...init } = options;
  let response = await send(path, init, skipAuth ? null : getAccessToken());

  if (response.status === 401 && !skipAuth && !NO_REFRESH_PATHS.has(pathOf(path))) {
    const fresh = await refreshAccessToken();
    if (fresh) response = await send(path, init, fresh);
  }

  const body = await readBody(response);
  if (!response.ok) {
    throw new ApiError(response.status, `Request failed with status ${response.status}`, body, retryAfterHeader(response));
  }
  return body as T;
}
