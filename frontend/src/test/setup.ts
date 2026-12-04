import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach } from 'vitest';
import { initI18n } from '../i18n';
import { resetMockState } from '../mocks/handlers';
import { server } from '../mocks/server';
import { overrideInitData } from '../telegram';

// recharts' ResponsiveContainer needs ResizeObserver, which jsdom lacks.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;

const i18n = initI18n('en');

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
beforeEach(async () => {
  // Default: launched from Telegram. Tests for the fallback clear it.
  overrideInitData('query_id=test&user=%7B%22id%22%3A1001%7D&hash=abc');
  await i18n.changeLanguage('en');
});
afterEach(() => {
  cleanup();
  server.resetHandlers();
  resetMockState();
  overrideInitData(null);
});
afterAll(() => server.close());
