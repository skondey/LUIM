/// <reference types="vite/client" />

interface Window {
  // Safari < 14.1 only exposes the prefixed constructor.
  webkitAudioContext?: typeof AudioContext;
}
