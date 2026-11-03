/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "true" where the backend has `analytics.enabled`; shows the cookie consent banner. */
  readonly VITE_ANALYTICS_ENABLED?: string;
}

interface Window {
  // Safari < 14.1 only exposes the prefixed constructor.
  webkitAudioContext?: typeof AudioContext;
}
