import { fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http } from 'msw';
import { describe, expect, it } from 'vitest';
import { i18n } from '../i18n';
import { mockState } from '../mocks/handlers';
import { server } from '../mocks/server';
import { renderWithProviders } from '../test/utils';
import { SettingsPage } from './Settings';
import { SessionGate } from '../SessionGate';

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
