import { screen } from '@testing-library/react';
import { render } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { StrictMode } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { App } from './App';
import { initI18n, pickLanguage } from './i18n';
import { mockState } from './mocks/handlers';
import { server } from './mocks/server';
import { getTelegramLanguage, overrideInitData, type TelegramWebApp } from './telegram';
import { createTestQueryClient } from './test/utils';

function renderApp(hash = '#/') {
  window.location.hash = hash;
  return render(<App queryClient={createTestQueryClient()} />);
}

describe('App', () => {
  it('asks to open the app from the bot when there is no Telegram initData', () => {
    overrideInitData(null);
    const requests: string[] = [];
    server.events.on('request:start', ({ request }) => requests.push(request.url));
    renderApp();
    expect(screen.getByRole('heading', { name: 'Open this app from the bot' })).toBeVisible();
    expect(screen.queryByRole('navigation')).toBeNull();
    expect(requests).toEqual([]);
    server.events.removeAllListeners();
  });

  it.each([
    ['start_bot_first', 403, 'Start the bot first'],
    ['not_allowed', 403, 'Invite only'],
    ['unauthorized', 401, 'Session expired'],
  ])('shows a dedicated screen for %s', async (code, status, title) => {
    server.use(
      http.get('*/api/v1/me', () =>
        HttpResponse.json({ error: { code, message: code } }, { status }),
      ),
    );
    renderApp();
    expect(await screen.findByRole('heading', { name: title })).toBeVisible();
  });

  it('renders the dashboard with readiness, today and connection banners', async () => {
    renderApp();
    expect(await screen.findByRole('heading', { name: 'Hi, Alex' })).toBeVisible();
    expect(await screen.findByText('72')).toBeVisible();
    // Readiness factors: localized names and effects (domain/readiness.py values).
    expect(screen.getByText('Body Battery')).toBeVisible();
    expect(screen.getByText('lowers')).toBeVisible();
    expect(screen.getByText(/Garmin key expires in 5 days/)).toBeVisible();
    expect(screen.getByRole('navigation', { name: 'Main menu' })).toBeVisible();
  });

  it("shows the hold banner and hides today's session during a training hold", async () => {
    mockState.me.user.training_hold = true;
    renderApp();
    expect(await screen.findByText('Training is paused')).toBeVisible();
    expect(screen.queryByRole('region', { name: "Today's session" })).toBeNull();
  });

  it('uses the language saved on the server', async () => {
    mockState.me.user.language = 'ru';
    renderApp();
    expect(await screen.findByRole('heading', { name: 'Привет, Alex' })).toBeVisible();
  });

  describe('server language vs Telegram client language', () => {
    afterEach(() => {
      delete window.Telegram;
    });

    // Regression: the Telegram client is English, the user saved Russian. Rendered like
    // main.tsx does (StrictMode, i18n started from Telegram's language_code), the UI used to
    // stay English: the language switched after the tree had mounted and StrictMode's
    // re-run of react-i18next's effects swallowed the re-render.
    it('renders in the language saved on the server, not the Telegram one', async () => {
      window.Telegram = {
        WebApp: { initDataUnsafe: { user: { id: 1, language_code: 'en' } } } as TelegramWebApp,
      };
      initI18n(pickLanguage(getTelegramLanguage()));
      mockState.me.user.language = 'ru';
      window.location.hash = '#/settings';
      render(
        <StrictMode>
          <App queryClient={createTestQueryClient()} />
        </StrictMode>,
      );
      expect(await screen.findByRole('link', { name: 'Главная' })).toBeVisible();
      expect(screen.getByRole('heading', { name: 'Настройки' })).toBeVisible();
      expect(screen.queryByRole('link', { name: 'Home' })).toBeNull();
    });
  });
});
