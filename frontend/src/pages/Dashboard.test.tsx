import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { mockState } from '../mocks/handlers';
import { SessionGate } from '../SessionGate';
import type { TelegramWebApp } from '../telegram';
import { renderWithProviders } from '../test/utils';
import { DashboardPage } from './Dashboard';

function renderDashboard() {
  return renderWithProviders(
    <SessionGate>
      <DashboardPage />
    </SessionGate>,
  );
}

describe('Dashboard onboarding banner', () => {
  afterEach(() => {
    delete window.Telegram;
  });

  it('new: asks for the OpenAI key and links to Connect', async () => {
    mockState.me.user.onboarding_state = 'new';
    mockState.me.connections.openai = { status: 'missing', last4: null, model: null };
    renderDashboard();
    expect(
      await screen.findByText('Connect your OpenAI key to start chatting with the coach.'),
    ).toBeVisible();
    expect(screen.getByRole('link', { name: 'Connect' })).toHaveAttribute('href', '/connect');
    // The generic "add your OpenAI key" connection banner would say the same thing twice.
    expect(screen.queryByText(/Add your OpenAI key/)).toBeNull();
  });

  it('chatting: points to the chat, with a button that closes the app inside Telegram', async () => {
    const close = vi.fn();
    window.Telegram = { WebApp: { close } as unknown as TelegramWebApp };
    mockState.me.user.onboarding_state = 'chatting';
    renderDashboard();
    expect(await screen.findByText('Ask the coach for a plan in the chat.')).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: 'Go to chat' }));
    expect(close).toHaveBeenCalledOnce();
  });

  it('chatting: no close button when Telegram cannot close the app', async () => {
    mockState.me.user.onboarding_state = 'chatting';
    renderDashboard();
    expect(await screen.findByText('Ask the coach for a plan in the chat.')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Go to chat' })).toBeNull();
  });

  it('active: no onboarding banner', async () => {
    renderDashboard();
    expect(await screen.findByRole('heading', { name: 'Hi, Alex' })).toBeVisible();
    expect(screen.queryByText(/Connect your OpenAI key to start/)).toBeNull();
    expect(screen.queryByText(/Ask the coach for a plan/)).toBeNull();
  });

  it('never mentions a questionnaire', async () => {
    for (const state of ['new', 'chatting', 'active'] as const) {
      mockState.me.user.onboarding_state = state;
      const { unmount, container } = renderDashboard();
      await screen.findByRole('heading', { name: 'Hi, Alex' });
      expect(container.textContent ?? '').not.toMatch(/questionnaire|setup is not finished/i);
      unmount();
    }
  });

  it('is translated to Russian', async () => {
    mockState.me.user.language = 'ru';
    mockState.me.user.onboarding_state = 'new';
    renderDashboard();
    expect(
      await screen.findByText('Подключите ключ OpenAI, чтобы начать общение с тренером.'),
    ).toBeVisible();
    expect(screen.getByRole('link', { name: 'Подключить' })).toBeVisible();
  });
});
