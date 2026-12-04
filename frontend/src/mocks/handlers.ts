// msw handlers implementing the /api/v1 contract (docs/mvp-design.md §4) on in-memory state.
// Used by vitest (src/test/setup.ts) and by `VITE_USE_MOCKS=true` dev mode (browser.ts).
// Status codes, error codes and `fields` keys follow backend/src/app/api (errors.py, schemas.py,
// services/*); src/api/contract.test.ts checks the success bodies against the OpenAPI snapshot.
// Magic inputs for exercising error paths:
//   - an API key containing "invalid" -> 422 invalid_key
//   - a Garmin key containing "down"  -> 502 upstream_unavailable
//   - an uploaded file named "fail.*"  -> the job ends as failed
import {
  http,
  HttpResponse,
  type DefaultBodyType,
  type HttpResponseResolver,
  type PathParams,
  type StrictRequest,
} from 'msw';
import { API_KEY_MAX_LENGTH, API_KEY_MIN_LENGTH } from '../lib/keys';
import { MAX_UPLOAD_MB } from '../lib/uploads';
import type {
  ApiErrorBody,
  HealthConstraint,
  Job,
  JobKind,
  Me,
  Profile,
  ProfilePatch,
  PutGarminRequest,
  PutGarminResponse,
  PutOpenAIRequest,
  PutOpenAIResponse,
  ResetScope,
  SettingsPatch,
  UploadKind,
} from '../api/types';
import { parseIsoDate, toIsoDate, today } from '../lib/dates';
import {
  makeActivities,
  makeConstraints,
  makeDailyMetrics,
  makeGoal,
  makeMe,
  makePlanSessions,
  makeProfile,
  makeReadiness,
  makeWeeklyLoad,
} from './data';

const API = '*/api/v1';

interface MockJob extends Job {
  polls: number;
  willFail: boolean;
}

interface MockState {
  me: Me;
  /** After POST /me/reset {scope: delete_all}: the user row is gone, every call is 403. */
  deleted: boolean;
  profile: Profile;
  constraints: HealthConstraint[];
  jobs: Map<number, MockJob>;
  nextJobId: number;
}

function initialState(): MockState {
  return {
    me: makeMe(),
    deleted: false,
    profile: makeProfile(),
    constraints: makeConstraints(),
    jobs: new Map(),
    nextJobId: 1,
  };
}

export let mockState: MockState = initialState();

export function resetMockState(): void {
  mockState = initialState();
}

export function apiError(
  status: number,
  code: string,
  message: string,
  fields?: Record<string, string>,
) {
  const body: ApiErrorBody = { error: { code, message, ...(fields ? { fields } : {}) } };
  return HttpResponse.json(body, { status });
}

function authorized(request: StrictRequest<DefaultBodyType>): boolean {
  const header = request.headers.get('Authorization') ?? '';
  return header.startsWith('tma ') && header.length > 'tma '.length;
}

/** Wraps a resolver with the initData + user-exists check every endpoint except /healthz does. */
function withAuth<P extends PathParams = PathParams>(
  resolver: HttpResponseResolver<P>,
): HttpResponseResolver<P> {
  return (info) => {
    if (!authorized(info.request))
      return apiError(401, 'unauthorized', 'Missing or invalid initData');
    if (mockState.deleted) return apiError(403, 'start_bot_first', 'send /start to the bot first');
    return resolver(info);
  };
}

const SETTINGS_KEYS = new Set<string>([
  'language',
  'timezone',
  'morning_time',
  'weekly_summary_enabled',
  'weekly_summary_time',
] satisfies (keyof SettingsPatch)[]);

const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/;

function isTimeZone(tz: string): boolean {
  try {
    new Intl.DateTimeFormat('en', { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

function daysUntil(iso: string): number {
  const date = parseIsoDate(iso);
  if (!date) return 0;
  return Math.round((date.getTime() - today().getTime()) / 86_400_000);
}

function enqueue(kind: JobKind, willFail = false): number {
  const id = mockState.nextJobId++;
  mockState.jobs.set(id, { id, kind, status: 'queued', last_error: null, polls: 0, willFail });
  return id;
}

/** Like FastAPI's request validation: one message per bad field, 422 validation_error. */
function invalid(fields: Record<string, string>) {
  return apiError(422, 'validation_error', 'invalid request', fields);
}

/** Backend `ApiKey`: stripped, 8..512 chars. Null when fine. */
function apiKeyError(raw: unknown): string | null {
  if (typeof raw !== 'string') return 'Field required';
  const length = raw.trim().length;
  if (length < API_KEY_MIN_LENGTH)
    return `String should have at least ${API_KEY_MIN_LENGTH} characters`;
  if (length > API_KEY_MAX_LENGTH)
    return `String should have at most ${API_KEY_MAX_LENGTH} characters`;
  return null;
}

/** services/training.check_range plus FastAPI's required `from`/`to` query params. */
function rangeFilter<T extends { date: string }>(rows: T[], url: URL, maxDays: number) {
  const from = url.searchParams.get('from');
  const to = url.searchParams.get('to');
  const fields: Record<string, string> = {};
  if (!from || !parseIsoDate(from))
    fields.from = from ? 'Input should be a valid date' : 'Field required';
  if (!to || !parseIsoDate(to)) fields.to = to ? 'Input should be a valid date' : 'Field required';
  if (Object.keys(fields).length > 0 || !from || !to) return invalid(fields);
  if (from > to) {
    return apiError(422, 'validation_error', '`from` must not be after `to`', { from: 'after to' });
  }
  if (daysUntil(to) - daysUntil(from) + 1 > maxDays) {
    return apiError(422, 'validation_error', `range is longer than ${maxDays} days`, {
      to: `max ${maxDays} days`,
    });
  }
  return HttpResponse.json(rows.filter((row) => row.date >= from && row.date <= to));
}

/** An integer query param within [min, max], FastAPI-style; `fallback` when absent. */
function intParam(url: URL, name: string, fallback: number, min: number, max: number) {
  const raw = url.searchParams.get(name);
  if (raw === null) return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value)) return { [name]: 'Input should be a valid integer' };
  if (value < min) return { [name]: `Input should be greater than or equal to ${min}` };
  if (value > max) return { [name]: `Input should be less than or equal to ${max}` };
  return value;
}

const UPLOAD_EXT = /\.(fit|gpx|tcx|csv|zip|pdf|png|jpe?g|txt)$/i;
const ACTIVITY_EXT = /\.(fit|gpx|tcx|csv|zip)$/i;

export const handlers = [
  http.get(`${API}/healthz`, () => HttpResponse.json({ status: 'ok' })),

  http.get(
    `${API}/me`,
    withAuth(() => HttpResponse.json(mockState.me)),
  ),

  http.patch(
    `${API}/me/settings`,
    withAuth(async ({ request }) => {
      const patch = (await request.json()) as SettingsPatch;
      const fields: Record<string, string> = {};
      // schemas.SettingsPatch: extra="forbid", and an explicit null is rejected.
      for (const [key, value] of Object.entries(patch)) {
        if (!SETTINGS_KEYS.has(key)) fields[key] = 'Extra inputs are not permitted';
        else if (value === null) fields[key] = 'must not be null';
      }
      if (patch.timezone !== undefined && !isTimeZone(patch.timezone))
        fields.timezone = 'Unknown time zone';
      if (patch.morning_time !== undefined && !TIME_RE.test(patch.morning_time))
        fields.morning_time = 'HH:MM';
      if (patch.weekly_summary_time !== undefined && !TIME_RE.test(patch.weekly_summary_time)) {
        fields.weekly_summary_time = 'HH:MM';
      }
      if (patch.language !== undefined && !['en', 'ru'].includes(patch.language))
        fields.language = 'en or ru';
      if (Object.keys(fields).length > 0)
        return apiError(422, 'validation_error', 'Invalid settings', fields);
      mockState.me = { ...mockState.me, user: { ...mockState.me.user, ...patch } };
      return HttpResponse.json(mockState.me);
    }),
  ),

  http.post(
    `${API}/me/reset`,
    withAuth(async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      // schemas.ResetRequest: extra="forbid", scope is a literal.
      const fields: Record<string, string> = {};
      for (const key of Object.keys(body)) {
        if (key !== 'scope') fields[key] = 'Extra inputs are not permitted';
      }
      if (!('scope' in body)) fields.scope = 'Field required';
      else if (body.scope !== 'start_over' && body.scope !== 'delete_all') {
        fields.scope = "Input should be 'start_over' or 'delete_all'";
      }
      if (Object.keys(fields).length > 0) return invalid(fields);
      const scope = body.scope as ResetScope;
      if (scope === 'delete_all') {
        mockState.deleted = true;
        return new HttpResponse(null, { status: 204 });
      }
      // Keys and Garmin data stay; profile, goal, plan, chat, check-ins, health notes, documents go.
      mockState.me.user = {
        ...mockState.me.user,
        onboarding_state: mockState.me.connections.openai.status === 'valid' ? 'chatting' : 'new',
        training_hold: false,
      };
      mockState.profile = {
        data: {},
        health: { injuries: null, health_issues: null, medications: null, preferences: null },
        skipped: [],
      };
      mockState.constraints = [];
      return HttpResponse.json(mockState.me);
    }),
  ),

  http.put(
    `${API}/credentials/openai`,
    withAuth(async ({ request }) => {
      const body = (await request.json()) as PutOpenAIRequest;
      const keyError = apiKeyError(body.api_key);
      const model = body.model?.trim();
      if (keyError) return invalid({ api_key: keyError });
      if (model !== undefined && (model.length < 1 || model.length > 64)) {
        return invalid({ model: 'String should have 1..64 characters' });
      }
      const apiKey = body.api_key.trim();
      if (apiKey.includes('invalid'))
        return apiError(422, 'invalid_key', 'OpenAI rejected the key');
      const response: PutOpenAIResponse = {
        status: 'valid',
        last4: apiKey.slice(-4),
        model: model ?? null,
      };
      mockState.me = {
        ...mockState.me,
        connections: { ...mockState.me.connections, openai: { ...response } },
      };
      return HttpResponse.json(response);
    }),
  ),

  http.delete(
    `${API}/credentials/openai`,
    withAuth(() => {
      mockState.me.connections.openai = { status: 'missing', last4: null, model: null };
      return new HttpResponse(null, { status: 204 });
    }),
  ),

  http.put(
    `${API}/credentials/garmin`,
    withAuth(async ({ request }) => {
      const body = (await request.json()) as PutGarminRequest;
      const fields: Record<string, string> = {};
      const keyError = apiKeyError(body.api_key);
      if (keyError) fields.api_key = keyError;
      if (!parseIsoDate(body.key_expires_at ?? ''))
        fields.key_expires_at = 'Input should be a valid date';
      if (Object.keys(fields).length > 0) return invalid(fields);
      if (body.key_expires_at < toIsoDate(today())) {
        return apiError(422, 'validation_error', 'the key has already expired', {
          key_expires_at: 'in the past',
        });
      }
      const apiKey = body.api_key.trim();
      if (apiKey.includes('invalid'))
        return apiError(422, 'invalid_key', 'Garmin rejected the key');
      if (apiKey.includes('down'))
        return apiError(502, 'upstream_unavailable', 'Garmin is unavailable');
      mockState.me.connections.garmin = {
        status: 'valid',
        last4: apiKey.slice(-4),
        key_expires_at: body.key_expires_at,
        days_left: daysUntil(body.key_expires_at),
        last_sync_at: mockState.me.connections.garmin.last_sync_at,
        last_error: null,
      };
      enqueue('garmin_sync');
      const response: PutGarminResponse = {
        status: 'valid',
        last4: apiKey.slice(-4),
        key_expires_at: body.key_expires_at,
      };
      return HttpResponse.json(response);
    }),
  ),

  http.delete(
    `${API}/credentials/garmin`,
    withAuth(() => {
      mockState.me.connections.garmin = {
        status: 'missing',
        last4: null,
        key_expires_at: null,
        days_left: null,
        last_sync_at: null,
        last_error: null,
      };
      return new HttpResponse(null, { status: 204 });
    }),
  ),

  http.post(
    `${API}/sync`,
    withAuth(() => {
      if (mockState.me.connections.garmin.status !== 'valid') {
        return apiError(409, 'garmin_not_connected', 'connect a valid Garmin key first');
      }
      return HttpResponse.json({ job_id: enqueue('garmin_sync') }, { status: 202 });
    }),
  ),

  http.post(
    `${API}/uploads`,
    withAuth(async ({ request }) => {
      const form = await request.formData();
      const file = form.get('file');
      if (!(file instanceof File))
        return apiError(422, 'validation_error', 'a `file` part is required', { file: 'required' });
      if (!UPLOAD_EXT.test(file.name)) {
        return apiError(422, 'validation_error', 'unsupported file type', { file: 'extension' });
      }
      if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
        return apiError(413, 'payload_too_large', `file is larger than ${MAX_UPLOAD_MB} MB`);
      }
      if (file.size === 0) {
        return apiError(422, 'validation_error', 'the file is empty', { file: 'empty' });
      }
      const kind: UploadKind = ACTIVITY_EXT.test(file.name) ? 'activity_import' : 'document';
      const jobId = enqueue(kind, file.name.toLowerCase().startsWith('fail.'));
      return HttpResponse.json({ job_id: jobId, kind }, { status: 202 });
    }),
  ),

  http.get(
    `${API}/jobs/:id`,
    withAuth<{ id: string }>(({ params }) => {
      const job = mockState.jobs.get(Number(params.id));
      if (!job) return apiError(404, 'not_found', 'no such job');
      // Each poll moves the job one step: queued -> running -> done|failed.
      job.polls += 1;
      if (job.status === 'queued') job.status = 'running';
      else if (job.status === 'running') {
        job.status = job.willFail ? 'failed' : 'done';
        if (job.willFail) job.last_error = 'Could not read the file';
        if (!job.willFail && job.kind === 'garmin_sync') {
          mockState.me.connections.garmin.last_sync_at = new Date().toISOString();
        }
      }
      const { id, kind, status, last_error } = job;
      return HttpResponse.json({ id, kind, status, last_error });
    }),
  ),

  http.get(
    `${API}/profile`,
    withAuth(() => HttpResponse.json(mockState.profile)),
  ),

  http.patch(
    `${API}/profile`,
    withAuth(async ({ request }) => {
      const patch = (await request.json()) as ProfilePatch;
      mockState.profile = {
        data: { ...mockState.profile.data, ...patch.data },
        health: { ...mockState.profile.health, ...patch.health },
        skipped: patch.skipped ? [...new Set(patch.skipped)] : mockState.profile.skipped,
      };
      return HttpResponse.json(mockState.profile);
    }),
  ),

  http.get(
    `${API}/health/constraints`,
    withAuth(() => HttpResponse.json(mockState.constraints)),
  ),

  http.patch(
    `${API}/health/constraints/:id`,
    withAuth<{ id: string }>(async ({ request, params }) => {
      const body = (await request.json()) as { active?: unknown };
      if (typeof body.active !== 'boolean') {
        return invalid({ active: 'Input should be a valid boolean' });
      }
      const constraint = mockState.constraints.find((c) => c.id === Number(params.id));
      if (!constraint) return apiError(404, 'not_found', 'no such constraint');
      constraint.active = body.active;
      return HttpResponse.json(constraint);
    }),
  ),

  http.get(
    `${API}/goals/active`,
    withAuth(() => HttpResponse.json(makeGoal())),
  ),

  http.get(
    `${API}/plan/sessions`,
    withAuth(({ request }) => rangeFilter(makePlanSessions(), new URL(request.url), 42)),
  ),

  http.get(
    `${API}/metrics/daily`,
    withAuth(({ request }) => rangeFilter(makeDailyMetrics(), new URL(request.url), 180)),
  ),

  http.get(
    `${API}/metrics/weekly-load`,
    withAuth(({ request }) => {
      const weeks = intParam(new URL(request.url), 'weeks', 12, 1, 52);
      if (typeof weeks !== 'number') return invalid(weeks);
      return HttpResponse.json(makeWeeklyLoad(weeks));
    }),
  ),

  http.get(
    `${API}/activities`,
    withAuth(({ request }) => {
      const url = new URL(request.url);
      const limit = intParam(url, 'limit', 20, 1, 100);
      if (typeof limit !== 'number') return invalid(limit);
      const before = url.searchParams.get('before');
      const beforeMs = before === null ? null : Date.parse(before);
      if (beforeMs !== null && Number.isNaN(beforeMs)) {
        return invalid({ before: 'Input should be a valid datetime' });
      }
      const rows = makeActivities().filter(
        (a) => beforeMs === null || Date.parse(a.start_time) < beforeMs,
      );
      return HttpResponse.json(rows.slice(0, limit));
    }),
  ),

  http.get(
    `${API}/readiness/today`,
    withAuth(() => HttpResponse.json(makeReadiness())),
  ),
];
