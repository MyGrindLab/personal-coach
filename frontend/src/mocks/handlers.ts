// msw handlers implementing the /api/v1 contract (docs/mvp-design.md §4) on in-memory state.
// Used by vitest (src/test/setup.ts) and by `VITE_USE_MOCKS=true` dev mode (browser.ts).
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
import type {
  ApiErrorBody,
  HealthConstraint,
  Job,
  JobKind,
  Me,
  Profile,
  ProfilePatch,
  PutGarminRequest,
  PutOpenAIRequest,
  SettingsPatch,
} from '../api/types';
import { parseIsoDate, today } from '../lib/dates';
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
  profile: Profile;
  constraints: HealthConstraint[];
  jobs: Map<number, MockJob>;
  nextJobId: number;
}

function initialState(): MockState {
  return {
    me: makeMe(),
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

/** Wraps a resolver with the initData check every endpoint except /healthz does. */
function withAuth<P extends PathParams = PathParams>(
  resolver: HttpResponseResolver<P>,
): HttpResponseResolver<P> {
  return (info) =>
    authorized(info.request)
      ? resolver(info)
      : apiError(401, 'unauthorized', 'Missing or invalid initData');
}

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

function rangeFilter<T extends { date: string }>(rows: T[], url: URL, maxDays: number) {
  const from = url.searchParams.get('from');
  const to = url.searchParams.get('to');
  if (!from || !to || !parseIsoDate(from) || !parseIsoDate(to) || from > to) {
    return apiError(422, 'validation_error', 'from/to are required', {
      from: 'required',
      to: 'required',
    });
  }
  if (daysUntil(to) - daysUntil(from) + 1 > maxDays) {
    return apiError(422, 'validation_error', `Range is longer than ${maxDays} days`);
  }
  return HttpResponse.json(rows.filter((row) => row.date >= from && row.date <= to));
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

  http.put(
    `${API}/credentials/openai`,
    withAuth(async ({ request }) => {
      const body = (await request.json()) as PutOpenAIRequest;
      if (!body.api_key || body.api_key.includes('invalid')) {
        return apiError(422, 'invalid_key', 'OpenAI rejected the key');
      }
      const openai = {
        status: 'valid' as const,
        last4: body.api_key.slice(-4),
        model: body.model ?? null,
      };
      mockState.me = { ...mockState.me, connections: { ...mockState.me.connections, openai } };
      return HttpResponse.json(openai);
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
      if (!parseIsoDate(body.key_expires_at ?? '')) {
        return apiError(422, 'validation_error', 'Invalid date', { key_expires_at: 'YYYY-MM-DD' });
      }
      if (!body.api_key || body.api_key.includes('invalid')) {
        return apiError(422, 'invalid_key', 'Garmin rejected the key');
      }
      if (body.api_key.includes('down'))
        return apiError(502, 'upstream_unavailable', 'Garmin is down');
      mockState.me.connections.garmin = {
        status: 'valid',
        last4: body.api_key.slice(-4),
        key_expires_at: body.key_expires_at,
        days_left: daysUntil(body.key_expires_at),
        last_sync_at: null,
        last_error: null,
      };
      enqueue('garmin_sync');
      return HttpResponse.json({
        status: 'valid',
        last4: body.api_key.slice(-4),
        key_expires_at: body.key_expires_at,
      });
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
        return apiError(409, 'garmin_not_connected', 'Garmin is not connected');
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
        return apiError(422, 'validation_error', 'file is required', { file: 'required' });
      if (!UPLOAD_EXT.test(file.name)) {
        return apiError(422, 'validation_error', 'Unsupported file type', { file: 'extension' });
      }
      const kind = ACTIVITY_EXT.test(file.name) ? 'activity_import' : 'document';
      const jobId = enqueue(kind, file.name.toLowerCase().startsWith('fail.'));
      return HttpResponse.json({ job_id: jobId, kind }, { status: 202 });
    }),
  ),

  http.get(
    `${API}/jobs/:id`,
    withAuth<{ id: string }>(({ params }) => {
      const job = mockState.jobs.get(Number(params.id));
      if (!job) return apiError(404, 'not_found', 'No such job');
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
        skipped: patch.skipped ?? mockState.profile.skipped,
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
        return apiError(422, 'validation_error', 'active must be a boolean', { active: 'boolean' });
      }
      const constraint = mockState.constraints.find((c) => c.id === Number(params.id));
      if (!constraint) return apiError(404, 'not_found', 'No such constraint');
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
      const weeks = Number(new URL(request.url).searchParams.get('weeks') ?? 12);
      return HttpResponse.json(makeWeeklyLoad(Number.isFinite(weeks) ? weeks : 12));
    }),
  ),

  http.get(
    `${API}/activities`,
    withAuth(({ request }) => {
      const limit = Number(new URL(request.url).searchParams.get('limit') ?? 20);
      return HttpResponse.json(makeActivities().slice(0, limit));
    }),
  ),

  http.get(
    `${API}/readiness/today`,
    withAuth(() => HttpResponse.json(makeReadiness())),
  ),
];
