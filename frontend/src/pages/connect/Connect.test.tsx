import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http } from 'msw';
import { apiError } from '../../mocks/handlers';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { GarminConnection, OpenAIConnection } from '../../api/types';
import { mockState } from '../../mocks/handlers';
import { server } from '../../mocks/server';
import { renderWithProviders } from '../../test/utils';
import { ConnectPage } from './ConnectPage';
import { GarminCard } from './GarminCard';
import { OpenAICard } from './OpenAICard';

const missingOpenAI: OpenAIConnection = { status: 'missing', last4: null, model: null };
const missingGarmin: GarminConnection = {
  status: 'missing',
  last4: null,
  key_expires_at: null,
  days_left: null,
  last_sync_at: null,
  last_error: null,
};

/** Records request bodies sent to a path while still letting the mock answer. */
function recordBodies(method: 'put' | 'patch', path: string): unknown[] {
  const bodies: unknown[] = [];
  server.use(
    http[method](`*/api/v1${path}`, async ({ request }) => {
      bodies.push(await request.clone().json());
      return undefined; // fall through to the default handler
    }),
  );
  return bodies;
}

describe('OpenAI key form', () => {
  it('shows the step-by-step guide with a link to the API keys page', () => {
    renderWithProviders(<OpenAICard connection={missingOpenAI} />);
    expect(screen.getByText('How to get an OpenAI key')).toBeVisible();
    expect(screen.getByRole('link', { name: 'platform.openai.com/api-keys' })).toHaveAttribute(
      'href',
      'https://platform.openai.com/api-keys',
    );
  });

  it('requires a key and does not call the API', async () => {
    const bodies = recordBodies('put', '/credentials/openai');
    renderWithProviders(<OpenAICard connection={missingOpenAI} />);
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText('Paste your OpenAI key.')).toBeVisible();
    expect(screen.getByLabelText('OpenAI API key')).toHaveAttribute('aria-invalid', 'true');
    expect(bodies).toHaveLength(0);
  });

  it('rejects something that is not an OpenAI key', async () => {
    const bodies = recordBodies('put', '/credentials/openai');
    renderWithProviders(<OpenAICard connection={missingOpenAI} />);
    await userEvent.type(screen.getByLabelText('OpenAI API key'), 'my password');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText(/doesn't look like an OpenAI key/)).toBeVisible();
    expect(bodies).toHaveLength(0);
  });

  it('shows a clear message when OpenAI rejects the key (422 invalid_key)', async () => {
    renderWithProviders(<OpenAICard connection={missingOpenAI} />);
    await userEvent.type(screen.getByLabelText('OpenAI API key'), 'sk-invalid-1234567890abcdef');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText(/OpenAI did not accept this key/)).toBeVisible();
  });

  it('asks for a model when the server has no default (422 on `model`)', async () => {
    server.use(
      http.put('*/api/v1/credentials/openai', () =>
        apiError(422, 'validation_error', 'no model configured on the server; pass `model`', {
          model: 'required',
        }),
      ),
    );
    renderWithProviders(<OpenAICard connection={missingOpenAI} />);
    await userEvent.type(screen.getByLabelText('OpenAI API key'), 'sk-proj-1234567890abcdWXYZ');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText(/The server has no default model/)).toBeVisible();
    expect(screen.getByLabelText('Model (optional)')).toHaveAttribute('aria-invalid', 'true');
  });

  it('sends a trimmed key (and the model when given) and confirms', async () => {
    const bodies = recordBodies('put', '/credentials/openai');
    renderWithProviders(<OpenAICard connection={missingOpenAI} />);
    await userEvent.type(screen.getByLabelText('OpenAI API key'), '  sk-proj-1234567890abcdWXYZ ');
    await userEvent.type(screen.getByLabelText('Model (optional)'), 'my-model');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText('OpenAI key saved and checked.')).toBeVisible();
    expect(bodies).toEqual([{ api_key: 'sk-proj-1234567890abcdWXYZ', model: 'my-model' }]);
    expect(mockState.me.connections.openai).toMatchObject({ status: 'valid', last4: 'WXYZ' });
    expect(screen.getByLabelText('OpenAI API key')).toHaveValue('');
  });
});

describe('Garmin key form', () => {
  const NOW = new Date(2026, 0, 20); // 20 Jan 2026
  // The mock API, like the backend, rejects a key_expires_at before *its* today.
  beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
  afterEach(() => vi.useRealTimers());

  function fillDate(value: string) {
    fireEvent.change(screen.getByLabelText('Created on'), { target: { value } });
  }

  it('links to the Garmin Personal API Token page', () => {
    renderWithProviders(<GarminCard connection={missingGarmin} now={NOW} />);
    expect(
      screen.getByRole('link', { name: 'connect.garmin.com/app/settings/personalApiToken' }),
    ).toHaveAttribute('href', 'https://connect.garmin.com/app/settings/personalApiToken');
  });

  it('computes key_expires_at from the creation date and validity', async () => {
    const bodies = recordBodies('put', '/credentials/garmin');
    renderWithProviders(<GarminCard connection={missingGarmin} now={NOW} />);
    await userEvent.type(screen.getByLabelText('Garmin Personal API key'), 'garmin-key-1234');
    fillDate('2026-01-10');
    await userEvent.selectOptions(screen.getByLabelText('Valid for'), '90');
    expect(screen.getByTestId('garmin-expiry')).toHaveTextContent('Expires on April 10, 2026');

    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText(/Garmin key saved/)).toBeVisible();
    expect(bodies).toEqual([{ api_key: 'garmin-key-1234', key_expires_at: '2026-04-10' }]);
  });

  it('requires a key', async () => {
    const bodies = recordBodies('put', '/credentials/garmin');
    renderWithProviders(<GarminCard connection={missingGarmin} now={NOW} />);
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText('Paste your Garmin key.')).toBeVisible();
    expect(bodies).toHaveLength(0);
  });

  it('rejects a creation date in the future', async () => {
    renderWithProviders(<GarminCard connection={missingGarmin} now={NOW} />);
    await userEvent.type(screen.getByLabelText('Garmin Personal API key'), 'garmin-key-1234');
    fillDate('2026-02-01');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText("The creation date can't be in the future.")).toBeVisible();
  });

  it('rejects a key that has already expired', async () => {
    renderWithProviders(<GarminCard connection={missingGarmin} now={NOW} />);
    await userEvent.type(screen.getByLabelText('Garmin Personal API key'), 'garmin-key-1234');
    fillDate('2025-11-01');
    await userEvent.selectOptions(screen.getByLabelText('Valid for'), '30');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText(/the key has already expired/)).toBeVisible();
  });

  it('shows Garmin rejecting the key and Garmin being down differently', async () => {
    renderWithProviders(<GarminCard connection={missingGarmin} now={NOW} />);
    const input = screen.getByLabelText('Garmin Personal API key');
    await userEvent.type(input, 'invalid-key');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText(/Garmin did not accept this key/)).toBeVisible();

    await userEvent.clear(input);
    await userEvent.type(input, 'down-key');
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }));
    expect(await screen.findByText(/not responding/)).toBeVisible();
  });
});

describe('Connect page', () => {
  it('shows statuses, expiry and runs "Sync now" until the job is done', async () => {
    renderWithProviders(<ConnectPage />, { route: '/connect' });
    expect(await screen.findByText(/Key …x9Y8/)).toBeVisible();
    expect(screen.getByText(/5 days left/)).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText('Sync finished.', {}, { timeout: 6000 })).toBeVisible();
  }, 10_000);

  it('deletes a key after confirmation', async () => {
    renderWithProviders(<ConnectPage />, { route: '/connect' });
    await screen.findByText(/Key …a1B2/);
    await userEvent.click(screen.getAllByRole('button', { name: 'Delete' })[0]!);
    expect(screen.getByText('Delete this key?')).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: 'Yes' }));
    await waitFor(() => expect(mockState.me.connections.openai.status).toBe('missing'));
    await waitFor(() => expect(screen.queryByText(/Key …a1B2/)).not.toBeInTheDocument());
  });
});
