import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { OpenAIConnection } from '../../api/types';
import { renderWithProviders } from '../../test/utils';
import { OpenAICard } from './OpenAICard';

const missing: OpenAIConnection = { status: 'missing', last4: null, model: null };
const KEY = 'sk-proj-SECRETSECRET-abcd1234';

describe('API keys are never displayed', () => {
  it('masks the input while typing and does not autofill', () => {
    renderWithProviders(<OpenAICard connection={missing} />);
    const input = screen.getByLabelText('OpenAI API key');
    expect(input).toHaveAttribute('type', 'password');
    expect(input).toHaveAttribute('autocomplete', 'off');
  });

  it('after a rejected key the page does not echo the key back', async () => {
    renderWithProviders(<OpenAICard connection={missing} />);
    await userEvent.type(screen.getByLabelText('OpenAI API key'), `${KEY}-invalid`);
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    await screen.findByRole('alert');
    expect(document.body.textContent).not.toContain('SECRETSECRET');
  });

  it('shows only the last 4 characters of a stored key', () => {
    renderWithProviders(<OpenAICard connection={{ status: 'valid', last4: '1234', model: 'm' }} />);
    expect(document.body.textContent).toContain('1234');
    expect(document.body.textContent).not.toMatch(/sk-[A-Za-z0-9_-]{6,}/);
  });
});
