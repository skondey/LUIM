import process from 'node:process';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { configDefaults, defineConfig } from 'vitest/config';

// Dev proxy target for /api. Override with LUIM_API_PROXY_TARGET when port 8000 is unavailable
// (e.g. a Windows reserved port range). Deliberately not VITE_-prefixed so it never reaches client code.
const DEFAULT_API_PROXY_TARGET = 'http://127.0.0.1:8000';
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

function resolveApiProxyTarget(raw: string | undefined): string {
  const value = raw?.trim() || DEFAULT_API_PROXY_TARGET;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`DDI_API_PROXY_TARGET is not a valid URL: "${value}"`);
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new Error(`DDI_API_PROXY_TARGET must use http:// or https://, got "${value}"`);
  }
  if (!LOOPBACK_HOSTS.has(url.hostname)) {
    throw new Error(
      `DDI_API_PROXY_TARGET must point to a loopback host (127.0.0.1, localhost or [::1]), got "${value}"`,
    );
  }
  return value;
}

const apiProxyTarget = resolveApiProxyTarget(process.env.DDI_API_PROXY_TARGET);

const projectRoot = fileURLToPath(new URL('.', import.meta.url));
// Brand logos live in the repo-level assets/brand folder. We import them through
// this alias instead of copying binaries into public/, so there is one source of truth.
const brandDir = fileURLToPath(new URL('../assets/brand', import.meta.url));
// Brand kit (colours, fonts, voice) shared with the Python side; one source of truth.
const brandKitFile = fileURLToPath(new URL('../discovery/brand_kit.json', import.meta.url));
// Default_Branding file (JSON, shared with the Python loader), the LUIM reference images and the vendored fonts.
const brandingDir = fileURLToPath(new URL('../config/branding', import.meta.url));
const luimAssetsDir = fileURLToPath(new URL('../design/luim/assets', import.meta.url));
const fontsDir = fileURLToPath(new URL('../assets/fonts', import.meta.url));

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@brand': brandDir,
      '@brandkit': brandKitFile,
      '@branding': brandingDir,
      '@luim-assets': luimAssetsDir,
      '@fonts': fontsDir,
    },
  },
  server: {
    port: 5173,
    // Set LUIM_ALLOWED_HOST only when using a temporary public tunnel.
    allowedHosts: process.env.DDI_ALLOWED_HOST ? [process.env.DDI_ALLOWED_HOST] : [],
    // Only expose the frontend itself, the brand folder and the brand kit file; never the repo root (.env lives there).
    fs: {
      allow: [projectRoot, brandDir, brandKitFile, brandingDir, luimAssetsDir, fontsDir],
    },
    proxy: {
      '/api': {
        target: apiProxyTarget,
        changeOrigin: true,
        // Run progress streams over WebSocket (/api/runs/{id}/events).
        ws: true,
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    // Playwright specs run with `npm run test:e2e`, never under vitest.
    exclude: [...configDefaults.exclude, 'e2e/**'],
  },
});
