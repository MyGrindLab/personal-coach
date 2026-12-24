import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { server } from '../mocks/server';
import { ApiError, apiRequest } from './client';

const url = (path: string) => `*/api/v1${path}`;

async function catchError(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    expect(error).toBeInstanceOf(ApiError);
    return error as ApiError;
  }
  throw new Error('expected the request to fail');
}

describe('apiRequest', () => {
  it('sends initData as "Authorization: tma <initData>" and JSON bodies', async () => {
    let auth: string | null = null;
    let contentType: string | null = null;
    let body: unknown = null;
    server.use(
      http.patch(url('/echo'), async ({ request }) => {
        auth = request.headers.get('Authorization');
        contentType = request.headers.get('Content-Type');
        body = await request.json();
        return HttpResponse.json({ ok: true });
      }),
    );
    const result = await apiRequest<{ ok: boolean }>('/echo', { method: 'PATCH', body: { a: 1 } });
    expect(result).toEqual({ ok: true });
    expect(auth).toBe('tma query_id=test&user=%7B%22id%22%3A1001%7D&hash=abc');
    expect(contentType).toBe('application/json');
    expect(body).toEqual({ a: 1 });
  });

  it('parses the {"error": {code, message, fields}} shape', async () => {
    server.use(
      http.patch(url('/me/settings'), () =>
        HttpResponse.json(
          { error: { code: 'validation_error', message: 'Bad', fields: { timezone: 'unknown' } } },
          { status: 422 },
        ),
      ),
    );
    const error = await catchError(apiRequest('/me/settings', { method: 'PATCH', body: {} }));
    expect(error.status).toBe(422);
    expect(error.code).toBe('validation_error');
    expect(error.message).toBe('Bad');
    expect(error.fields).toEqual({ timezone: 'unknown' });
  });

  it.each([
    [401, 'unauthorized'],
    [403, 'not_allowed'],
    [403, 'start_bot_first'],
    [409, 'garmin_not_connected'],
    [413, 'payload_too_large'],
    [502, 'upstream_unavailable'],
  ])('keeps status %i and code %s', async (status, code) => {
    server.use(
      http.get(url('/x'), () => HttpResponse.json({ error: { code, message: code } }, { status })),
    );
    const error = await catchError(apiRequest('/x'));
    expect(error.status).toBe(status);
    expect(error.code).toBe(code);
    expect(error.fields).toBeUndefined();
  });

  it('maps a non-JSON error page (e.g. proxy 502) to bad_response', async () => {
    server.use(
      http.get(url('/x'), () => new HttpResponse('<html>Bad Gateway</html>', { status: 502 })),
    );
    const error = await catchError(apiRequest('/x'));
    expect(error.status).toBe(502);
    expect(error.code).toBe('bad_response');
  });

  it('maps JSON without the error envelope to bad_response', async () => {
    server.use(http.get(url('/x'), () => HttpResponse.json({ detail: 'nope' }, { status: 500 })));
    const error = await catchError(apiRequest('/x'));
    expect(error.code).toBe('bad_response');
    expect(error.status).toBe(500);
  });

  it('maps a network failure to network_error with status 0', async () => {
    server.use(http.get(url('/x'), () => HttpResponse.error()));
    const error = await catchError(apiRequest('/x'));
    expect(error.code).toBe('network_error');
    expect(error.status).toBe(0);
  });

  it('returns undefined for 204 No Content', async () => {
    await expect(apiRequest('/credentials/openai', { method: 'DELETE' })).resolves.toBeUndefined();
  });

  it('gets 401 from the mocks when there is no initData', async () => {
    const { overrideInitData } = await import('../telegram');
    overrideInitData('');
    const error = await catchError(apiRequest('/me'));
    expect(error.code).toBe('unauthorized');
  });
});
