import { screen } from '@testing-library/react';
import { render } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { App } from './App';
import { mockState } from './mocks/handlers';
import { server } from './mocks/server';
import { overrideInitData } from './telegram';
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
});
