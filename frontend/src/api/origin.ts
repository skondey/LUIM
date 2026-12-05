/**
 * Browser transport origin configuration.
 *
 * `null` keeps the development, same-origin transport: HTTP requests stay
 * relative and WebSockets follow the page's `http:`/`https:` scheme. A
 * non-null HTTP origin is an absolute production API authority. The optional
 * WebSocket origin must use the matching authority and is otherwise derived
 * from the HTTP origin.
 */
export interface PublicApiConfig {
  readonly httpOrigin: string | null;
  readonly wsOrigin: string | null;
}

interface PublicApiEnv {
  readonly PROD?: boolean;
  readonly MODE?: string;
  readonly VITE_API_BASE_URL?: string;
  readonly VITE_API_WS_URL?: string;
}

export class OriginConfigurationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'OriginConfigurationError';
  }
}

function configurationError(message: string): never {
  throw new OriginConfigurationError(message);
}

/**
 * Validate and normalize one configured origin. The input must already be in
 * canonical form: scheme and host are lowercase, there is no trailing slash,
 * path, query, fragment, wildcard, or user-info component.
 */
function validateOrigin(raw: unknown, scheme: 'https:' | 'wss:', label: string): string {
  if (typeof raw !== 'string' || raw.length === 0) {
    return configurationError(`${label} must be a non-empty ${scheme}// origin`);
  }
  if (raw !== raw.trim()) {
    return configurationError(`${label} must not contain surrounding whitespace`);
  }
  if (raw.includes('*')) {
    return configurationError(`${label} must not contain a wildcard`);
  }

  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    return configurationError(`${label} is not a valid URL`);
  }

  if (parsed.protocol !== scheme) {
    return configurationError(`${label} must use ${scheme}//`);
  }
  if (!parsed.hostname || parsed.username || parsed.password) {
    return configurationError(`${label} must not contain user-info or an empty host`);
  }
  if (parsed.pathname !== '/' || parsed.search || parsed.hash) {
    return configurationError(`${label} must contain only a scheme, host, and optional port`);
  }

  // URL.origin is the browser's canonical representation. Requiring the raw
  // value to equal it rejects trailing slashes, default ports, uppercase
  // schemes/hosts, and other values that are not normalized configuration.
  if (raw !== parsed.origin) {
    return configurationError(`${label} must be a normalized origin without a trailing slash`);
  }
  if (parsed.hostname.includes('*') || parsed.host.includes('*')) {
    return configurationError(`${label} must not contain a wildcard`);
  }
  return parsed.origin;
}

function normalizeOptionalEnvironmentValue(value: unknown): string | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'string') {
    return String(value);
  }
  return value === '' ? null : value;
}

/**
 * Build the public browser transport configuration from Vite's public
 * environment. Development intentionally works with no API variables and
 * therefore keeps the Vite loopback proxy in use. Production requires an API
 * origin before any browser request can be resolved.
 */
export function publicApiConfigFromEnv(env: PublicApiEnv = import.meta.env): PublicApiConfig {
  const rawHttpOrigin = normalizeOptionalEnvironmentValue(env.VITE_API_BASE_URL);
  const rawWsOrigin = normalizeOptionalEnvironmentValue(env.VITE_API_WS_URL);
  const production = env.MODE === 'production' || (env.PROD === true && env.MODE === undefined);

  // A development server/test build must keep the Vite proxy and page-origin
  // WebSocket behavior even when a production variable is present in the shell.
  if (!production) return { httpOrigin: null, wsOrigin: null };

  if (rawHttpOrigin === null) {
    if (rawWsOrigin !== null) {
      return configurationError('VITE_API_WS_URL cannot be set without VITE_API_BASE_URL');
    }
    if (production) {
      return configurationError('VITE_API_BASE_URL is required in production');
    }
    return { httpOrigin: null, wsOrigin: null };
  }

  const httpOrigin = validateOrigin(rawHttpOrigin, 'https:', 'VITE_API_BASE_URL');
  const wsOrigin = rawWsOrigin === null ? null : validateOrigin(rawWsOrigin, 'wss:', 'VITE_API_WS_URL');
  if (wsOrigin !== null && !sameAuthority(httpOrigin, wsOrigin)) {
    return configurationError('VITE_API_WS_URL must match the API origin authority');
  }
  return { httpOrigin, wsOrigin };
}

/** Configuration used by browser transports in this build. */
export const publicApiConfig: PublicApiConfig = publicApiConfigFromEnv();

function sameAuthority(httpOrigin: string, wsOrigin: string): boolean {
  const http = new URL(httpOrigin);
  const ws = new URL(wsOrigin);
  return http.hostname === ws.hostname && http.port === ws.port;
}

function validateConfig(config: PublicApiConfig): { httpOrigin: string | null; wsOrigin: string | null } {
  if (!config || typeof config !== 'object') {
    return configurationError('A public API configuration is required');
  }

  const httpOrigin = config.httpOrigin;
  const wsOrigin = config.wsOrigin;
  if (httpOrigin === null) {
    if (wsOrigin !== null) {
      return configurationError('A WebSocket origin requires an API origin');
    }
    return { httpOrigin: null, wsOrigin: null };
  }

  const validatedHttpOrigin = validateOrigin(httpOrigin, 'https:', 'API origin');
  const validatedWsOrigin = wsOrigin === null ? null : validateOrigin(wsOrigin, 'wss:', 'WebSocket origin');
  if (validatedWsOrigin !== null && !sameAuthority(validatedHttpOrigin, validatedWsOrigin)) {
    return configurationError('WebSocket origin must match the API origin authority');
  }
  return { httpOrigin: validatedHttpOrigin, wsOrigin: validatedWsOrigin };
}

function endpointUrl(path: string, origin: string): URL {
  if (typeof path !== 'string' || path.length === 0 || !path.startsWith('/api/')) {
    return configurationError('Browser transport paths must begin with /api/');
  }
  if (path.startsWith('//') || path.includes('\\') || /[\u0000-\u001f\u007f]/.test(path)) {
    return configurationError('Browser transport path is malformed');
  }

  let resolved: URL;
  try {
    resolved = new URL(path, origin);
  } catch {
    return configurationError('Browser transport path is malformed');
  }
  if (resolved.origin !== origin || !resolved.pathname.startsWith('/api/')) {
    return configurationError('Browser transport path must remain on the configured API origin');
  }
  if (resolved.hash) {
    return configurationError('Browser transport paths must not contain fragments');
  }
  return resolved;
}

function relativeEndpoint(resolved: URL): string {
  return `${resolved.pathname}${resolved.search}`;
}

/** Resolve a validated `/api/...` endpoint for HTTP browser requests. */
export function apiUrl(path: string, config: PublicApiConfig = publicApiConfig): string {
  const { httpOrigin } = validateConfig(config);
  if (httpOrigin === null) {
    return relativeEndpoint(endpointUrl(path, 'http://relative.invalid'));
  }
  return endpointUrl(path, httpOrigin).toString();
}

function developmentWebSocketOrigin(): string {
  if (typeof window === 'undefined') {
    return configurationError('A WebSocket origin is required outside a browser');
  }
  if (window.location.protocol === 'https:') return `wss://${window.location.host}`;
  if (window.location.protocol === 'http:') return `ws://${window.location.host}`;
  return configurationError('Development WebSockets require an http: or https: page');
}

/** Resolve a validated `/api/...` endpoint for WebSocket browser requests. */
export function wsUrl(path: string, config: PublicApiConfig = publicApiConfig): string {
  const validated = validateConfig(config);
  const wsOrigin = validated.httpOrigin === null
    ? developmentWebSocketOrigin()
    : validated.wsOrigin ?? validated.httpOrigin.replace(/^https:/, 'wss:');
  return endpointUrl(path, wsOrigin).toString();
}
