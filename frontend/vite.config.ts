/// <reference types="vitest/config" />
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { buildAllowedHosts } from './src/lib/devHosts';

// The Mini App always talks to the API through the same origin: /api is proxied.
// In compose the API service is reachable as http://api:8000.
const apiTarget = process.env.API_PROXY_TARGET ?? 'http://api:8000';
// The Telegram bot webhook (POST /tg/..., JSON body + X-Telegram-Bot-Api-Secret-Token) arrives
// through the same tunnel and is proxied to the bot service. http-proxy streams the body and
// forwards all request headers as-is; changeOrigin stays false so the Host is not rewritten.
const botTarget = process.env.BOT_PROXY_TARGET ?? 'http://bot:8081';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: true,
    // Telegram opens the app through an HTTPS tunnel: `make tunnel` (*.trycloudflare.com) or the
    // user's own tunnel on a custom domain, taken from MINI_APP_URL / WEBHOOK_BASE_URL.
    allowedHosts: buildAllowedHosts([process.env.MINI_APP_URL, process.env.WEBHOOK_BASE_URL]),
    proxy: {
      '/api': { target: apiTarget, changeOrigin: false },
      '/tg': { target: botTarget, changeOrigin: false },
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
