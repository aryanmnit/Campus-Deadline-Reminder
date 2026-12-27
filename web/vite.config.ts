import react from '@vitejs/plugin-react';
/* Vitest's defineConfig is Vite's plus the `test` field, so one file configures
   both without pulling in extra typings. */
import { defineConfig } from 'vitest/config';

/**
 * The dev server proxies /api to the API container, so the URL shape is
 * identical in development and production. In production nginx serves this
 * bundle and reverse-proxies /api/* to the same API, which is what removes CORS
 * entirely and lets the session live in an httpOnly cookie.
 */
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // Matches the `api` service in infra/docker-compose.yml. Overriding this
      // would need @types/node for process.env, which is not on the approved
      // dependency list, so the target is a constant.
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: true,
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./vitest.setup.ts'],
    css: false,
  },
});
