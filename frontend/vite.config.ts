import process from 'node:process';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { loadEnv } from 'vite';
import { configDefaults, defineConfig } from 'vitest/config';

const DEFAULT_API_PROXY_TARGET = 'http://127.0.0.1:8000';
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);
const projectRoot = fileURLToPath(new URL('.', import.meta.url));

function resolveApiProxyTarget(raw: string | undefined): string {
  const value = raw?.trim() || DEFAULT_API_PROXY_TARGET;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`LUIM_API_PROXY_TARGET is not a valid URL: "${value}"`);
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new Error(`LUIM_API_PROXY_TARGET must use http:// or https://, got "${value}"`);
  }
  if (!LOOPBACK_HOSTS.has(url.hostname)) {
    throw new Error(
      `LUIM_API_PROXY_TARGET must point to a loopback host (127.0.0.1, localhost or [::1]), got "${value}"`,
    );
  }
  return value;
}

function configuredEnvironmentValue(name: string, loaded: Record<string, string>): string | undefined {
  // Process variables override .env files, including an explicitly supplied empty value.
  return Object.prototype.hasOwnProperty.call(process.env, name) ? process.env[name] : loaded[name];
}

function validateProductionOrigin(raw: string | undefined, protocol: 'https:' | 'wss:', name: string): string {
  if (!raw) throw new Error(`${name} is required in production`);
  if (raw !== raw.trim()) throw new Error(`${name} must not contain surrounding whitespace`);
  if (raw.includes('*')) throw new Error(`${name} must not contain a wildcard`);

  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error(`${name} is not a valid URL`);
  }
  if (parsed.protocol !== protocol) throw new Error(`${name} must use ${protocol}//`);
  if (!parsed.hostname || parsed.username || parsed.password) {
    throw new Error(`${name} must not contain user-info or an empty host`);
  }
  if (parsed.pathname !== '/' || parsed.search || parsed.hash) {
    throw new Error(`${name} must contain only a scheme, host, and optional port`);
  }
  if (raw !== parsed.origin) {
    throw new Error(`${name} must be a normalized origin without a trailing slash`);
  }
  return parsed.origin;
}

function validateProductionOrigins(loaded: Record<string, string>): void {
  const apiOrigin = validateProductionOrigin(
    configuredEnvironmentValue('VITE_API_BASE_URL', loaded),
    'https:',
    'VITE_API_BASE_URL',
  );
  const wsRaw = configuredEnvironmentValue('VITE_API_WS_URL', loaded);
  if (wsRaw === undefined || wsRaw === '') return;

  const wsOrigin = validateProductionOrigin(wsRaw, 'wss:', 'VITE_API_WS_URL');
  const api = new URL(apiOrigin);
  const ws = new URL(wsOrigin);
  if (api.hostname !== ws.hostname || api.port !== ws.port) {
    throw new Error('VITE_API_WS_URL must match the API origin authority');
  }
}
// Brand logos live in the repo-level assets/brand folder. We import them through
// this alias instead of copying binaries into public/, so there is one source of truth.
const brandDir = fileURLToPath(new URL('../assets/brand', import.meta.url));
// Brand kit (colours, fonts, voice) shared with the Python side; one source of truth.
const brandKitFile = fileURLToPath(new URL('../discovery/brand_kit.json', import.meta.url));
// Default_Branding file (JSON, shared with the Python loader), the LUIM reference images and the vendored fonts.
const brandingDir = fileURLToPath(new URL('../config/branding', import.meta.url));
const luimAssetsDir = fileURLToPath(new URL('../design/luim/assets', import.meta.url));
const fontsDir = fileURLToPath(new URL('../assets/fonts', import.meta.url));

export default defineConfig(({ command, mode }) => {
  const isDevelopmentServer = command === 'serve' && mode === 'development';
  if (command === 'build' && mode === 'production') {
    validateProductionOrigins(loadEnv(mode, projectRoot, ''));
  }

  const developmentServer = isDevelopmentServer
    ? {
        port: 5173,
        // Set LUIM_ALLOWED_HOST only when using a temporary public tunnel.
        allowedHosts: process.env.DDI_ALLOWED_HOST ? [process.env.DDI_ALLOWED_HOST] : [],
        // Only expose the frontend itself, the brand folder and the brand kit file; never the repo root (.env lives there).
        fs: {
          allow: [projectRoot, brandDir, brandKitFile, brandingDir, luimAssetsDir, fontsDir],
        },
        proxy: {
          '/api': {
            target: resolveApiProxyTarget(process.env.LUIM_API_PROXY_TARGET),
            changeOrigin: true,
            // Run progress streams over WebSocket (/api/runs/{id}/events).
            ws: true,
          },
        },
      }
    : undefined;

  return {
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
    ...(developmentServer ? { server: developmentServer } : {}),
    test: {
      environment: 'jsdom',
      setupFiles: ['./src/test/setup.ts'],
      include: ['src/**/*.test.{ts,tsx}'],
      // Playwright specs run with `npm run test:e2e`, never under vitest.
      exclude: [...configDefaults.exclude, 'e2e/**'],
    },
  };
});
