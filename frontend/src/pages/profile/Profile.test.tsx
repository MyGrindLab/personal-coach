import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { mockState } from '../../mocks/handlers';
import { renderWithProviders } from '../../test/utils';
import { ProfilePage } from './ProfilePage';

describe('Profile', () => {
  it('saves edited fields', async () => {
    renderWithProviders(<ProfilePage />, { route: '/profile' });
    const weight = await screen.findByLabelText('Weight, kg');
    await userEvent.clear(weight);
    await userEvent.type(weight, '74,5');
    await userEvent.click(screen.getByRole('checkbox', { name: 'Mon' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Profile saved.')).toBeVisible();
    expect(mockState.profile.data.weight_kg).toBe(74.5);
    expect(mockState.profile.data.availability?.days).toContain('mon');
  });

  it('rejects a non-number', async () => {
    renderWithProviders(<ProfilePage />, { route: '/profile' });
    const age = await screen.findByLabelText('Age');
    await userEvent.clear(age);
    await userEvent.type(age, 'old');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Enter a number.')).toBeVisible();
    expect(mockState.profile.data.age).toBe(34);
  });

  it('rejects numbers outside the API bounds before sending', async () => {
    renderWithProviders(<ProfilePage />, { route: '/profile' });
    const age = await screen.findByLabelText('Age');
    await userEvent.clear(age);
    await userEvent.type(age, '34.5');
    const height = screen.getByLabelText('Height, cm');
    await userEvent.clear(height);
    await userEvent.type(height, '90');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Enter a whole number from 10 to 100.')).toBeVisible();
    expect(screen.getByText('Enter a number from 100 to 250.')).toBeVisible();
    expect(mockState.profile.data.age).toBe(34);
  });

  it('turns a health limit off', async () => {
    renderWithProviders(<ProfilePage />, { route: '/profile' });
    const limits = await screen.findByRole('region', { name: 'Training limits' });
    const toggle = await within(limits).findByRole('switch', { name: /No jumping exercises/ });
    expect(toggle).toBeChecked();
    await userEvent.click(toggle);
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(mockState.constraints.find((c) => c.id === 2)?.active).toBe(false);
  });
});
