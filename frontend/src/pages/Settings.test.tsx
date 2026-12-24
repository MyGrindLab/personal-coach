import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http } from 'msw';
import { describe, expect, it } from 'vitest';
import { i18n } from '../i18n';
import { mockState } from '../mocks/handlers';
import { server } from '../mocks/server';
import { renderWithProviders } from '../test/utils';
import { SettingsPage } from './Settings';
import { SessionGate } from '../SessionGate';
import { AppRoutes } from '../App';

function renderSettings() {
  return renderWithProviders(
    <SessionGate>
      <SettingsPage />
    </SessionGate>,
    { route: '/settings' },
  );
}

describe('Settings', () => {
  it('sends only the changed fields and confirms', async () => {
    const bodies: unknown[] = [];
    server.use(
      http.patch('*/api/v1/me/settings', async ({ request }) => {
        bodies.push(await request.clone().json());
        return undefined;
      }),
    );
    renderSettings();
    const morning = await screen.findByLabelText('Morning plan at');
    expect(morning).toHaveValue('07:00');
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();

    fireEvent.change(morning, { target: { value: '06:30' } });
    await userEvent.click(screen.getByRole('switch', { name: 'Weekly summary on Sundays' }));
    expect(screen.queryByLabelText('Weekly summary at')).not.toBeInTheDocument();
    await userEvent.click(save);

    expect(await screen.findByText('Settings saved.')).toBeVisible();
    expect(bodies).toEqual([{ morning_time: '06:30', weekly_summary_enabled: false }]);
    expect(mockState.me.user).toMatchObject({
      morning_time: '06:30',
      weekly_summary_enabled: false,
    });
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('switches the UI language after saving', async () => {
    renderSettings();
    await userEvent.selectOptions(await screen.findByLabelText('Language'), 'ru');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Настройки сохранены.')).toBeVisible();
    expect(i18n.language).toBe('ru');
    expect(mockState.me.user.language).toBe('ru');
  });

  it('lists IANA time zones and keeps the saved one selected', async () => {
    renderSettings();
    const select = await screen.findByLabelText('Time zone');
    expect(select).toHaveValue('Europe/Berlin');
    await userEvent.selectOptions(select, 'Asia/Tokyo');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Settings saved.');
    expect(mockState.me.user.timezone).toBe('Asia/Tokyo');
  });

  it('shows the server error when saving fails', async () => {
    server.use(
      http.patch('*/api/v1/me/settings', () =>
        Response.json({ error: { code: 'upstream_unavailable', message: 'x' } }, { status: 502 }),
      ),
    );
    renderSettings();
    fireEvent.change(await screen.findByLabelText('Morning plan at'), {
      target: { value: '08:00' },
    });
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(/not responding/)).toBeVisible();
  });
});

describe('Settings: start over / delete all', () => {
  function renderApp() {
    return renderWithProviders(
      <SessionGate>
        <AppRoutes />
      </SessionGate>,
      { route: '/settings' },
    );
  }

  function recordResets() {
    const bodies: unknown[] = [];
    server.use(
      http.post('*/api/v1/me/reset', async ({ request }) => {
        bodies.push(await request.clone().json());
        return undefined;
      }),
    );
    return bodies;
  }

  it('asks before starting over; cancel sends nothing', async () => {
    const bodies = recordResets();
    renderApp();
    await userEvent.click(await screen.findByRole('button', { name: 'Start over' }));

    const confirm = screen.getByRole('group', { name: /start over\? This can't be undone/ });
    expect(within(confirm).getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await userEvent.click(within(confirm).getByRole('button', { name: 'Cancel' }));

    expect(screen.queryByRole('group', { name: /start over\?/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Start over' })).toBeVisible();
    expect(bodies).toEqual([]);
    expect(mockState.profile.data.age).toBe(34);
  });

  it('starts over after confirming and lands on the dashboard with fresh data', async () => {
    const bodies = recordResets();
    const { queryClient } = renderApp();
    queryClient.setQueryData(['profile'], mockState.profile); // stale off-screen data
    await userEvent.click(await screen.findByRole('button', { name: 'Start over' }));
    await userEvent.click(screen.getByRole('button', { name: 'Yes, start over' }));

    expect(await screen.findByRole('heading', { name: 'Hi, Alex' })).toBeVisible();
    expect(bodies).toEqual([{ scope: 'start_over' }]);
    expect(screen.getByText('Ask the coach for a plan in the chat.')).toBeVisible();
    expect(mockState.profile.data).toEqual({});
    expect(queryClient.getQueryData(['profile'])).toBeUndefined();
  });

  it('asks before deleting everything; cancel sends nothing', async () => {
    const bodies = recordResets();
    renderApp();
    await userEvent.click(await screen.findByRole('button', { name: 'Delete all my data' }));
    expect(screen.getByRole('button', { name: 'Yes, delete everything' })).toHaveClass(
      'button--danger',
    );
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('button', { name: 'Delete all my data' })).toBeVisible();
    expect(bodies).toEqual([]);
    expect(mockState.deleted).toBe(false);
  });

  it('deletes everything after confirming and shows "start the bot first"', async () => {
    const bodies = recordResets();
    renderApp();
    await userEvent.click(await screen.findByRole('button', { name: 'Delete all my data' }));
    await userEvent.click(screen.getByRole('button', { name: 'Yes, delete everything' }));

    expect(await screen.findByRole('heading', { name: 'Start the bot first' })).toBeVisible();
    expect(bodies).toEqual([{ scope: 'delete_all' }]);
    expect(screen.queryByRole('heading', { name: 'Settings' })).toBeNull();
  });

  it('shows the server error and stays on Settings when the reset fails', async () => {
    server.use(
      http.post('*/api/v1/me/reset', () =>
        Response.json({ error: { code: 'internal_error', message: 'x' } }, { status: 500 }),
      ),
    );
    renderApp();
    await userEvent.click(await screen.findByRole('button', { name: 'Start over' }));
    await userEvent.click(screen.getByRole('button', { name: 'Yes, start over' }));

    expect(await screen.findByText(/Something went wrong on the server/)).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Settings' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start over' })).toBeEnabled();
  });

  it('is translated to Russian', async () => {
    mockState.me.user.language = 'ru';
    renderApp();
    expect(await screen.findByRole('heading', { name: 'Начать заново' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Удалить все мои данные' })).toBeVisible();
  });
});
