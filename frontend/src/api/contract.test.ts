// Contract drift test: src/api/types.ts and the msw mocks vs the backend's /api/v1 contract.
//
// The source of truth is the backend's OpenAPI document, snapshotted from the running API into
// src/api/contract/openapi.json. Refresh it after a backend contract change (stack up via `make up`):
//
//   curl -s http://localhost:$FRONTEND_PORT/api/v1/openapi.json > frontend/src/api/contract/openapi.json
//   make fmt
//
// Then this test says what drifted. Three checks:
//   1. Endpoints: every operation in the snapshot is one the app knows (and vice versa), with the
//      response schema the hooks expect.
//   2. Types: for each Pydantic model, the TS interface has exactly the same keys, the same nullable
//      keys and the same optional keys; enums/literals have exactly the same values. The key lists
//      below are checked against the TS types at compile time, and against the snapshot at runtime.
//   3. Mocks: every msw handler's success body validates against the snapshot's response schema.
//
// Free-form JSON on the wire (`dict[str, Any]`: profile.data, goal.target/assessment, plan
// session.session, constraint value) is not covered by OpenAPI; those shapes come from the
// backend's domain models (see the header of types.ts).
import { describe, expect, it } from 'vitest';
import openapiJson from './contract/openapi.json';
import { apiRequest } from './client';
import type {
  ActivitySummary,
  ConstraintKind,
  ConstraintSource,
  Connections,
  DailyMetric,
  FactorEffect,
  GarminConnection,
  GarminStatus,
  Goal,
  GoalStatus,
  HealthConstraint,
  Job,
  JobAccepted,
  JobStatus,
  Language,
  Me,
  MeUser,
  OnboardingState,
  OpenAIConnection,
  OpenAIStatus,
  PlanSessionItem,
  PlanSessionStatus,
  Profile,
  ProfileData,
  ProfileHealth,
  ProfilePatch,
  PutGarminRequest,
  PutGarminResponse,
  PutOpenAIRequest,
  PutOpenAIResponse,
  Readiness,
  ReadinessFactor,
  ReadinessLabel,
  ResetRequest,
  ResetScope,
  SettingsPatch,
  UploadAccepted,
  UploadKind,
  WeeklyLoad,
} from './types';

// --- a minimal OpenAPI / JSON Schema model ----------------------------------------------

interface Schema {
  $ref?: string;
  type?: string;
  enum?: unknown[];
  const?: unknown;
  format?: string;
  anyOf?: Schema[];
  items?: Schema;
  properties?: Record<string, Schema>;
  required?: string[];
  additionalProperties?: boolean | Schema;
  default?: unknown;
}

interface Operation {
  responses: Record<string, { content?: Record<string, { schema?: Schema }> }>;
}

interface OpenApiDoc {
  paths: Record<string, Record<string, Operation>>;
  components: { schemas: Record<string, Schema> };
}

const doc = openapiJson as unknown as OpenApiDoc;
const PREFIX = '/api/v1';

function refName(ref: string): string {
  return ref.replace('#/components/schemas/', '');
}

function schemaNamed(name: string): Schema {
  const schema = doc.components.schemas[name];
  if (!schema) throw new Error(`schema ${name} is not in the OpenAPI snapshot`);
  return schema;
}

function deref(schema: Schema): Schema {
  return schema.$ref ? deref(schemaNamed(refName(schema.$ref))) : schema;
}

const isNullable = (schema: Schema) => (schema.anyOf ?? []).some((s) => s.type === 'null');

function enumValues(schema: Schema): unknown[] | undefined {
  const s = deref(schema);
  if (s.enum) return s.enum;
  if (s.const !== undefined) return [s.const];
  const branches = (s.anyOf ?? []).filter((b) => b.type !== 'null');
  if (branches.length === 1 && branches[0]) return enumValues(branches[0]);
  return undefined;
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const DATE_TIME_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$/;

/** Validates a JSON value against a schema; returns human-readable problems (empty = valid). */
function validate(value: unknown, schema: Schema, path = '$'): string[] {
  const s = deref(schema);
  if (s.anyOf) {
    const results = s.anyOf.map((branch) => validate(value, branch, path));
    return results.some((r) => r.length === 0) ? [] : (results[0] ?? []);
  }
  if (s.const !== undefined && value !== s.const) return [`${path}: expected ${String(s.const)}`];
  if (s.enum && !s.enum.includes(value)) return [`${path}: ${String(value)} not in enum`];
  switch (s.type) {
    case 'null':
      return value === null ? [] : [`${path}: expected null`];
    case 'boolean':
      return typeof value === 'boolean' ? [] : [`${path}: expected boolean`];
    case 'integer':
      return Number.isInteger(value) ? [] : [`${path}: expected integer, got ${String(value)}`];
    case 'number':
      return typeof value === 'number' ? [] : [`${path}: expected number`];
    case 'string': {
      if (typeof value !== 'string') return [`${path}: expected string`];
      if (s.format === 'date' && !DATE_RE.test(value)) return [`${path}: expected a date`];
      if (s.format === 'date-time' && !DATE_TIME_RE.test(value)) {
        return [`${path}: expected a date-time with an offset`];
      }
      return [];
    }
    case 'array':
      if (!Array.isArray(value)) return [`${path}: expected array`];
      return s.items ? value.flatMap((item, i) => validate(item, s.items!, `${path}[${i}]`)) : [];
    case 'object': {
      if (typeof value !== 'object' || value === null || Array.isArray(value)) {
        return [`${path}: expected object`];
      }
      const record = value as Record<string, unknown>;
      if (!s.properties) return []; // free-form dict
      const problems: string[] = [];
      for (const key of s.required ?? []) {
        if (!(key in record)) problems.push(`${path}.${key}: missing`);
      }
      for (const [key, item] of Object.entries(record)) {
        const prop = s.properties[key];
        if (!prop) problems.push(`${path}.${key}: not in the contract`);
        else problems.push(...validate(item, prop, `${path}.${key}`));
      }
      return problems;
    }
    default:
      return []; // `Any`
  }
}

// --- 1. endpoints ---------------------------------------------------------------------------

type Method = 'get' | 'post' | 'put' | 'patch' | 'delete';

interface Endpoint {
  method: Method;
  /** OpenAPI path under /api/v1. */
  path: string;
  status: number;
  /** Response schema name; `[Name]` for a list; null for no body. */
  response: string | [string] | null;
}

const ENDPOINTS: Endpoint[] = [
  { method: 'get', path: '/healthz', status: 200, response: null }, // {"status": "ok"}, untyped
  { method: 'get', path: '/me', status: 200, response: 'Me' },
  { method: 'patch', path: '/me/settings', status: 200, response: 'Me' },
  { method: 'post', path: '/me/reset', status: 200, response: 'Me' }, // scope=start_over
  { method: 'post', path: '/me/reset', status: 204, response: null }, // scope=delete_all
  { method: 'put', path: '/credentials/openai', status: 200, response: 'PutOpenAIResponse' },
  { method: 'delete', path: '/credentials/openai', status: 204, response: null },
  { method: 'put', path: '/credentials/garmin', status: 200, response: 'PutGarminResponse' },
  { method: 'delete', path: '/credentials/garmin', status: 204, response: null },
  { method: 'post', path: '/sync', status: 202, response: 'JobAccepted' },
  { method: 'post', path: '/uploads', status: 202, response: 'UploadAccepted' },
  { method: 'get', path: '/jobs/{job_id}', status: 200, response: 'JobOut' },
  { method: 'get', path: '/profile', status: 200, response: 'ProfileOut' },
  { method: 'patch', path: '/profile', status: 200, response: 'ProfileOut' },
  { method: 'get', path: '/health/constraints', status: 200, response: ['ConstraintOut'] },
  {
    method: 'patch',
    path: '/health/constraints/{constraint_id}',
    status: 200,
    response: 'ConstraintOut',
  },
  { method: 'get', path: '/goals/active', status: 200, response: 'GoalOut' },
  { method: 'get', path: '/plan/sessions', status: 200, response: ['PlanSessionOut'] },
  { method: 'get', path: '/metrics/daily', status: 200, response: ['DailyMetricOut'] },
  { method: 'get', path: '/metrics/weekly-load', status: 200, response: ['WeeklyLoadOut'] },
  { method: 'get', path: '/activities', status: 200, response: ['ActivityOut'] },
  { method: 'get', path: '/readiness/today', status: 200, response: 'ReadinessOut' },
];

function responseSchema(endpoint: Endpoint): Schema | undefined {
  const op = doc.paths[PREFIX + endpoint.path]?.[endpoint.method];
  return op?.responses[String(endpoint.status)]?.content?.['application/json']?.schema;
}

function describeSchema(schema: Schema | undefined): string | [string] | null {
  if (!schema || Object.keys(schema).length === 0) return null;
  if (schema.$ref) return refName(schema.$ref);
  if (schema.type === 'array' && schema.items?.$ref) return [refName(schema.items.$ref)];
  return JSON.stringify(schema);
}

describe('contract: endpoints', () => {
  it('the app knows every operation the API exposes, and no others', () => {
    const api = Object.entries(doc.paths)
      .flatMap(([path, ops]) => Object.keys(ops).map((m) => `${m.toUpperCase()} ${path}`))
      .sort();
    // One operation can be listed once per success status (POST /me/reset: 200 and 204).
    const app = [
      ...new Set(ENDPOINTS.map((e) => `${e.method.toUpperCase()} ${PREFIX}${e.path}`)),
    ].sort();
    expect(app).toEqual(api);
  });

  it.each(ENDPOINTS.map((e) => [`${e.method.toUpperCase()} ${e.path}`, e] as const))(
    '%s answers %#',
    (_name, endpoint) => {
      const op = doc.paths[PREFIX + endpoint.path]?.[endpoint.method];
      expect(Object.keys(op?.responses ?? {})).toContain(String(endpoint.status));
      if (endpoint.path !== '/healthz') {
        expect(describeSchema(responseSchema(endpoint))).toEqual(endpoint.response);
      }
    },
  );
});

// --- 2. types --------------------------------------------------------------------------------

type NullableKeys<T> = { [K in keyof T]-?: null extends T[K] ? K : never }[keyof T];
type OptionalKeys<T> = { [K in keyof T]-?: object extends Pick<T, K> ? K : never }[keyof T];
type Missing<All, Listed> = [Exclude<All, Listed>] extends [never]
  ? []
  : [missing: Exclude<All, Listed>];

/** Compile-time exhaustive list of a subset of keys (or literal values). */
const exactly =
  <All>() =>
  <const L extends readonly All[]>(list: L, ..._missing: Missing<All, L[number]>): L =>
    list;

interface Shape {
  keys: readonly string[];
  nullable: readonly string[];
  optional: readonly string[];
}

function shape<T>() {
  return <
    const K extends readonly (keyof T & string)[],
    const N extends readonly (NullableKeys<T> & string)[],
    const O extends readonly (OptionalKeys<T> & string)[],
  >(
    spec: { keys: K; nullable: N; optional: O },
    ..._missing: Missing<keyof T, K[number]> extends []
      ? Missing<NullableKeys<T>, N[number]> extends []
        ? Missing<OptionalKeys<T>, O[number]>
        : Missing<NullableKeys<T>, N[number]>
      : Missing<keyof T, K[number]>
  ): Shape => spec;
}

/** schema name -> the TS type's shape. Response models have no optional keys. */
const SHAPES: Record<string, Shape> = {
  MeUser: shape<MeUser>()({
    keys: [
      'telegram_id',
      'first_name',
      'language',
      'timezone',
      'morning_time',
      'weekly_summary_enabled',
      'weekly_summary_time',
      'onboarding_state',
      'training_hold',
    ],
    nullable: [],
    optional: [],
  }),
  OpenAIConnection: shape<OpenAIConnection>()({
    keys: ['status', 'last4', 'model'],
    nullable: ['last4', 'model'],
    optional: [],
  }),
  GarminConnection: shape<GarminConnection>()({
    keys: ['status', 'last4', 'key_expires_at', 'days_left', 'last_sync_at', 'last_error'],
    nullable: ['last4', 'key_expires_at', 'days_left', 'last_sync_at', 'last_error'],
    optional: [],
  }),
  Connections: shape<Connections>()({ keys: ['openai', 'garmin'], nullable: [], optional: [] }),
  Me: shape<Me>()({ keys: ['user', 'connections'], nullable: [], optional: [] }),
  SettingsPatch: shape<SettingsPatch>()({
    keys: ['language', 'timezone', 'morning_time', 'weekly_summary_enabled', 'weekly_summary_time'],
    // Nullable in the schema, but the backend rejects an explicit null: TS rightly omits it.
    nullable: [],
    optional: [
      'language',
      'timezone',
      'morning_time',
      'weekly_summary_enabled',
      'weekly_summary_time',
    ],
  }),
  ResetRequest: shape<ResetRequest>()({ keys: ['scope'], nullable: [], optional: [] }),
  PutOpenAIRequest: shape<PutOpenAIRequest>()({
    keys: ['api_key', 'model'],
    nullable: [],
    optional: ['model'],
  }),
  PutOpenAIResponse: shape<PutOpenAIResponse>()({
    keys: ['status', 'last4', 'model'],
    nullable: ['model'],
    optional: [],
  }),
  PutGarminRequest: shape<PutGarminRequest>()({
    keys: ['api_key', 'key_expires_at'],
    nullable: [],
    optional: [],
  }),
  PutGarminResponse: shape<PutGarminResponse>()({
    keys: ['status', 'last4', 'key_expires_at'],
    nullable: [],
    optional: [],
  }),
  JobAccepted: shape<JobAccepted>()({ keys: ['job_id'], nullable: [], optional: [] }),
  UploadAccepted: shape<UploadAccepted>()({ keys: ['job_id', 'kind'], nullable: [], optional: [] }),
  JobOut: shape<Job>()({
    keys: ['id', 'kind', 'status', 'last_error'],
    nullable: ['last_error'],
    optional: [],
  }),
  ProfileDataPatch: shape<ProfileData>()({
    keys: [
      'age',
      'sex',
      'height_cm',
      'weight_kg',
      'sports',
      'experience',
      'weekly_volume',
      'availability',
      'equipment',
      'location',
    ],
    nullable: [
      'age',
      'sex',
      'height_cm',
      'weight_kg',
      'sports',
      'experience',
      'weekly_volume',
      'availability',
      'equipment',
      'location',
    ],
    optional: [
      'age',
      'sex',
      'height_cm',
      'weight_kg',
      'sports',
      'experience',
      'weekly_volume',
      'availability',
      'equipment',
      'location',
    ],
  }),
  WeeklyVolume: shape<NonNullable<ProfileData['weekly_volume']>>()({
    keys: ['hours', 'km'],
    nullable: ['hours', 'km'],
    optional: ['hours', 'km'],
  }),
  Availability: shape<NonNullable<ProfileData['availability']>>()({
    keys: ['days', 'minutes', 'preferred_time'],
    nullable: ['days', 'minutes', 'preferred_time'],
    optional: ['days', 'minutes', 'preferred_time'],
  }),
  ProfileHealth: shape<ProfileHealth>()({
    keys: ['injuries', 'health_issues', 'medications', 'preferences'],
    nullable: ['injuries', 'health_issues', 'medications', 'preferences'],
    // Defaults on the Pydantic side, but always serialized in responses.
    optional: [],
  }),
  ProfileHealthPatch: shape<NonNullable<ProfilePatch['health']>>()({
    keys: ['injuries', 'health_issues', 'medications', 'preferences'],
    nullable: ['injuries', 'health_issues', 'medications', 'preferences'],
    optional: ['injuries', 'health_issues', 'medications', 'preferences'],
  }),
  ProfileOut: shape<Profile>()({ keys: ['data', 'health', 'skipped'], nullable: [], optional: [] }),
  ProfilePatch: shape<ProfilePatch>()({
    keys: ['data', 'health', 'skipped'],
    // Nullable in the schema (null = no change); the app just omits them.
    nullable: [],
    optional: ['data', 'health', 'skipped'],
  }),
  ConstraintOut: shape<HealthConstraint>()({
    keys: ['id', 'kind', 'value', 'description', 'source', 'active'],
    // `value` is `Any` (JSON, which includes null).
    nullable: ['value'],
    optional: [],
  }),
  GoalOut: shape<Goal>()({
    keys: ['id', 'status', 'sport', 'description', 'target', 'assessment'],
    nullable: ['assessment'],
    optional: [],
  }),
  PlanSessionOut: shape<PlanSessionItem>()({
    keys: ['id', 'date', 'status', 'session'],
    nullable: [],
    optional: [],
  }),
  DailyMetricOut: shape<DailyMetric>()({
    keys: [
      'date',
      'sleep_h',
      'sleep_score',
      'hrv_avg',
      'hrv_status',
      'bb_max',
      'bb_min',
      'resting_hr',
      'stress_avg',
      'steps',
      'vo2max',
      'weight_kg',
    ],
    nullable: [
      'sleep_h',
      'sleep_score',
      'hrv_avg',
      'hrv_status',
      'bb_max',
      'bb_min',
      'resting_hr',
      'stress_avg',
      'steps',
      'vo2max',
      'weight_kg',
    ],
    optional: [],
  }),
  WeeklyLoadOut: shape<WeeklyLoad>()({
    keys: ['week_start', 'duration_min', 'distance_km', 'sessions', 'training_load'],
    nullable: ['training_load'],
    optional: [],
  }),
  ActivityOut: shape<ActivitySummary>()({
    keys: ['id', 'start_time', 'sport', 'duration_s', 'distance_m', 'avg_hr', 'training_load'],
    nullable: ['duration_s', 'distance_m', 'avg_hr', 'training_load'],
    optional: [],
  }),
  ReadinessFactor: shape<ReadinessFactor>()({
    keys: ['name', 'value', 'baseline', 'effect'],
    nullable: ['value', 'baseline'],
    optional: [],
  }),
  ReadinessOut: shape<Readiness>()({
    keys: ['date', 'score', 'label', 'factors'],
    nullable: ['score'],
    optional: [],
  }),
};

/** Request-only models: their optional keys follow `required`. Response models: none optional. */
const REQUEST_MODELS = new Set([
  'SettingsPatch',
  'ResetRequest',
  'PutOpenAIRequest',
  'PutGarminRequest',
  'ProfileDataPatch',
  'WeeklyVolume',
  'Availability',
  'ProfileHealthPatch',
  'ProfilePatch',
  'ConstraintPatch',
]);

/** Schemas FastAPI adds that are not part of our contract (its 422 shape is replaced by ours). */
const NOT_OURS = new Set(['HTTPValidationError', 'ValidationError']);
/** Covered by ENUMS below, or a request body the app builds inline. */
const NO_SHAPE = new Set([
  'ConstraintKind',
  'ConstraintSource',
  'GoalStatus',
  'JobStatus',
  'OnboardingState',
  'SessionStatus',
  'ConstraintPatch', // { active: boolean } in useToggleConstraint
]);
/** In TS a nullable request field is just optional: the app never sends null. */
const NULLABLE_ONLY_IN_SCHEMA = new Set(['SettingsPatch', 'ProfilePatch', 'PutOpenAIRequest']);

describe('contract: types', () => {
  it('every schema in the snapshot is mirrored', () => {
    const unmirrored = Object.keys(doc.components.schemas).filter(
      (name) => !SHAPES[name] && !NOT_OURS.has(name) && !NO_SHAPE.has(name),
    );
    expect(unmirrored).toEqual([]);
  });

  it.each(Object.entries(SHAPES))(
    '%s has the same keys, nullability and optionality',
    (name, ts) => {
      const schema = schemaNamed(name);
      const props = schema.properties ?? {};
      const sorted = (xs: readonly string[]) => [...xs].sort();

      expect(sorted(ts.keys)).toEqual(sorted(Object.keys(props)));

      const nullable = Object.entries(props)
        .filter(([, p]) => isNullable(p) || (p.type === undefined && !p.$ref && !p.anyOf))
        .map(([k]) => k);
      if (!NULLABLE_ONLY_IN_SCHEMA.has(name)) expect(sorted(ts.nullable)).toEqual(sorted(nullable));

      const required = new Set(schema.required ?? []);
      const optional = REQUEST_MODELS.has(name)
        ? Object.keys(props).filter((k) => !required.has(k))
        : []; // response fields with defaults are still always serialized
      expect(sorted(ts.optional)).toEqual(sorted(optional));
    },
  );

  // [where in the snapshot, the TS union's values (compile-time exhaustive)]
  const ENUMS: [string, readonly unknown[]][] = [
    ['OnboardingState', exactly<OnboardingState>()(['new', 'chatting', 'active'])],
    ['MeUser.language', exactly<Language>()(['en', 'ru'])],
    ['OpenAIConnection.status', exactly<OpenAIStatus>()(['missing', 'valid', 'invalid'])],
    [
      'GarminConnection.status',
      exactly<GarminStatus>()(['missing', 'valid', 'invalid', 'expired']),
    ],
    ['SettingsPatch.language', exactly<Language>()(['en', 'ru'])],
    ['ResetRequest.scope', exactly<ResetScope>()(['start_over', 'delete_all'])],
    ['PutOpenAIResponse.status', exactly<PutOpenAIResponse['status']>()(['valid'])],
    ['PutGarminResponse.status', exactly<PutGarminResponse['status']>()(['valid'])],
    ['UploadAccepted.kind', exactly<UploadKind>()(['activity_import', 'document'])],
    ['JobStatus', exactly<JobStatus>()(['queued', 'running', 'done', 'failed'])],
    [
      'ConstraintKind',
      exactly<ConstraintKind>()([
        'max_hr_zone',
        'max_hr_bpm',
        'max_rpe',
        'max_session_min',
        'no_impact',
        'avoid_tag',
        'avoid_exercise',
        'no_training',
      ]),
    ],
    ['ConstraintSource', exactly<ConstraintSource>()(['profile', 'document', 'chat', 'manual'])],
    ['GoalStatus', exactly<GoalStatus>()(['draft', 'proposed', 'active', 'archived'])],
    ['SessionStatus', exactly<PlanSessionStatus>()(['planned', 'done', 'skipped', 'modified'])],
    ['ReadinessOut.label', exactly<ReadinessLabel>()(['high', 'moderate', 'low', 'unknown'])],
    ['ReadinessFactor.effect', exactly<FactorEffect>()(['positive', 'neutral', 'negative'])],
  ];

  it.each(ENUMS)('%s has the same values', (where, values) => {
    const [name = '', prop] = where.split('.');
    const schema = prop ? schemaNamed(name).properties?.[prop] : schemaNamed(name);
    expect(schema, where).toBeDefined();
    expect([...(enumValues(schema!) ?? [])].sort()).toEqual([...values].sort());
  });
});

// --- 3. mocks ---------------------------------------------------------------------------------

function listOrOne(endpoint: Endpoint): Schema {
  const schema = responseSchema(endpoint);
  if (!schema) throw new Error(`no ${endpoint.status} schema for ${endpoint.path}`);
  return schema;
}

/** The first listed (the body-carrying) success response of an operation. */
const endpoint = (method: Method, path: string) => {
  const found = ENDPOINTS.find((e) => e.method === method && e.path === path);
  if (!found) throw new Error(`unknown endpoint ${method} ${path}`);
  return found;
};

describe('contract: msw mocks answer with contract-shaped bodies', () => {
  const from = '2026-01-01';
  const to = '2026-01-31';

  // [endpoint, request]: success-path requests against the default handlers.
  const CASES: [Endpoint, () => Promise<unknown>][] = [
    [endpoint('get', '/me'), () => apiRequest('/me')],
    [
      endpoint('patch', '/me/settings'),
      () => apiRequest('/me/settings', { method: 'PATCH', body: { timezone: 'Asia/Tokyo' } }),
    ],
    [
      endpoint('put', '/credentials/openai'),
      () =>
        apiRequest('/credentials/openai', {
          method: 'PUT',
          body: { api_key: 'sk-proj-1234567890abcdef' },
        }),
    ],
    [
      endpoint('put', '/credentials/garmin'),
      () =>
        apiRequest('/credentials/garmin', {
          method: 'PUT',
          body: { api_key: 'garmin-key-1234', key_expires_at: '2099-01-01' },
        }),
    ],
    [
      endpoint('post', '/me/reset'),
      () => apiRequest('/me/reset', { method: 'POST', body: { scope: 'start_over' } }),
    ],
    [endpoint('post', '/sync'), () => apiRequest('/sync', { method: 'POST' })],
    [
      endpoint('get', '/jobs/{job_id}'),
      async () => {
        const { job_id } = await apiRequest<JobAccepted>('/sync', { method: 'POST' });
        return apiRequest(`/jobs/${job_id}`);
      },
    ],
    [endpoint('get', '/profile'), () => apiRequest('/profile')],
    [
      endpoint('patch', '/profile'),
      () =>
        apiRequest('/profile', {
          method: 'PATCH',
          body: { data: { age: 35 }, health: { medications: null }, skipped: ['location'] },
        }),
    ],
    [endpoint('get', '/health/constraints'), () => apiRequest('/health/constraints')],
    [
      endpoint('patch', '/health/constraints/{constraint_id}'),
      () => apiRequest('/health/constraints/1', { method: 'PATCH', body: { active: false } }),
    ],
    [endpoint('get', '/goals/active'), () => apiRequest('/goals/active')],
    [endpoint('get', '/plan/sessions'), () => apiRequest(`/plan/sessions?from=${from}&to=${to}`)],
    [endpoint('get', '/metrics/daily'), () => apiRequest(`/metrics/daily?from=${from}&to=${to}`)],
    [endpoint('get', '/metrics/weekly-load'), () => apiRequest('/metrics/weekly-load?weeks=4')],
    [endpoint('get', '/activities'), () => apiRequest('/activities?limit=5')],
    [endpoint('get', '/readiness/today'), () => apiRequest('/readiness/today')],
  ];

  it.each(CASES.map(([e, run]) => [`${e.method.toUpperCase()} ${e.path}`, e, run] as const))(
    '%s',
    async (_name, e, run) => {
      expect(validate(await run(), listOrOne(e))).toEqual([]);
    },
  );

  it('POST /uploads (jsdom cannot send multipart through msw, so the body shape is checked)', () => {
    const body: UploadAccepted = { job_id: 1, kind: 'document' };
    expect(validate(body, listOrOne(endpoint('post', '/uploads')))).toEqual([]);
  });

  it('the validator catches drift', () => {
    const schema = listOrOne(endpoint('get', '/me'));
    expect(validate({ user: {}, connections: {}, extra: 1 }, schema)).toContain(
      '$.extra: not in the contract',
    );
    expect(
      validate(
        { id: '1', kind: 'garmin_sync', status: 'done', last_error: null },
        schemaNamed('JobOut'),
      ),
    ).toEqual(['$.id: expected integer, got 1']);
  });
});
