import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { configDefaults, defineConfig } from 'vitest/config';

const projectRoot = fileURLToPath(new URL('.', import.meta.url));
// Brand logos live in the repo-level assets/brand folder. We import them through
// this alias instead of copying binaries into public/, so there is one source of truth.
const brandDir = fileURLToPath(new URL('../assets/brand', import.meta.url));
// Brand kit (colours, fonts, voice) shared with the Python side; one source of truth.
const brandKitFile = fileURLToPath(new URL('../discovery/brand_kit.json', import.meta.url));

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@brand': brandDir,
      '@brandkit': brandKitFile,
    },
  },
  server: {
    port: 5173,
    // Only expose the frontend itself, the brand folder and the brand kit file; never the repo root (.env lives there).
    fs: {
      allow: [projectRoot, brandDir, brandKitFile],
    },
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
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
