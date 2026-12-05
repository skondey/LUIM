/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Absolute HTTPS backend origin used by production browser requests. */
  readonly VITE_API_BASE_URL: string;
  /** Optional matching WSS backend origin; derived from VITE_API_BASE_URL when unset. */
  readonly VITE_API_WS_URL?: string;
  /** "true" where the backend has `analytics.enabled`; shows the cookie consent banner. */
  readonly VITE_ANALYTICS_ENABLED?: string;
}

interface Window {
  // Safari < 14.1 only exposes the prefixed constructor.
  webkitAudioContext?: typeof AudioContext;
}
