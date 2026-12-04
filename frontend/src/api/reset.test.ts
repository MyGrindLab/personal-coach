// POST /me/reset error handling, against the msw mock of the backend contract.
import { describe, expect, it } from 'vitest';
import { mockState } from '../mocks/handlers';
import { ApiError, apiRequest } from './client';
import type { Me } from './types';

async function catchError(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    expect(error).toBeInstanceOf(ApiError);
    return error as ApiError;
  }
  throw new Error('expected the request to fail');
}

const reset = (body: unknown) => apiRequest<Me | undefined>('/me/reset', { method: 'POST', body });

describe('POST /me/reset', () => {
  it('start_over answers with the fresh Me', async () => {
    mockState.me.user.training_hold = true;
    const me = await reset({ scope: 'start_over' });
    expect(me?.user).toMatchObject({ onboarding_state: 'chatting', training_hold: false });
    expect(me?.connections.openai.status).toBe('valid'); // keys stay
  });

  it('start_over without a valid OpenAI key goes back to `new`', async () => {
    mockState.me.connections.openai = { status: 'missing', last4: null, model: null };
    const me = await reset({ scope: 'start_over' });
    expect(me?.user.onboarding_state).toBe('new');
  });

  it('delete_all answers 204, then every call is 403 start_bot_first', async () => {
    await expect(reset({ scope: 'delete_all' })).resolves.toBeUndefined();
    const error = await catchError(apiRequest('/me'));
    expect(error).toMatchObject({ status: 403, code: 'start_bot_first' });
  });

  it.each([
    ['an unknown scope', { scope: 'everything' }, 'scope'],
    ['a missing scope', {}, 'scope'],
    ['an extra field', { scope: 'start_over', force: true }, 'force'],
  ])('rejects %s with 422 validation_error', async (_name, body, field) => {
    const error = await catchError(reset(body));
    expect(error).toMatchObject({ status: 422, code: 'validation_error' });
    expect(error.fields).toHaveProperty(field);
    expect(mockState.deleted).toBe(false);
  });
});
