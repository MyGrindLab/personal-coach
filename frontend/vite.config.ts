/// <reference types="vitest/config" />
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The Mini App always talks to the API through the same origin: /api is proxied.
// In compose the API service is reachable as http://api:8000.
const apiTarget = process.env.API_PROXY_TARGET ?? 'http://api:8000';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: true,
    // Telegram opens the app through an HTTPS tunnel (make tunnel).
    allowedHosts: ['.trycloudflare.com'],
    proxy: {
      '/api': { target: apiTarget, changeOrigin: false },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    restoreMocks: true,
    // e2e/ is a separate Playwright package (own package.json + tsconfig); `make e2e` runs it.
    include: ['src/**/*.test.{ts,tsx}'],
  },
});
