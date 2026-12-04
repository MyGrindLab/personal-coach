// Mirror of the /api/v1 contract (docs/mvp-design.md §4) and the plan schema (§5.6).
// The backend's Pydantic models in backend/src/app/api/schemas.py are the other half.
// Any drift between the two is a bug: src/api/contract.test.ts checks these types and the
// msw mocks against the backend's OpenAPI snapshot (src/api/contract/openapi.json).
//
// Backend conventions worth knowing:
//   - ids are integers; dates are "YYYY-MM-DD"; date-times are ISO 8601 with an offset.
//   - text the backend may not have (first_name, goal/activity sport, constraint description)
//     comes back as "" rather than null.
//   - `goal.target`, `goal.assessment`, `plan session.session` and `profile.data` are free-form
//     JSON on the wire (`dict[str, Any]`); their shapes here come from the domain models
//     (domain/goals.py, domain/plans/schema.py, schemas.ProfileDataPatch).

export type Language = 'en' | 'ru';

/** "HH:MM" */
export type TimeOfDay = string;
/** "YYYY-MM-DD" */
export type IsoDate = string;
/** ISO 8601 date-time */
export type IsoDateTime = string;

/**
 * Chat-first onboarding: `new` = no valid OpenAI key yet; `chatting` = key connected, no accepted
 * plan; `active` = a plan was accepted (scheduled morning/weekly messages run).
 */
export type OnboardingState = 'new' | 'chatting' | 'active';

export interface MeUser {
  telegram_id: number;
  first_name: string;
  language: Language;
  timezone: string;
  morning_time: TimeOfDay;
  weekly_summary_enabled: boolean;
  weekly_summary_time: TimeOfDay;
  onboarding_state: OnboardingState;
  training_hold: boolean;
}

export type OpenAIStatus = 'missing' | 'valid' | 'invalid';
export type GarminStatus = 'missing' | 'valid' | 'invalid' | 'expired';

export interface OpenAIConnection {
  status: OpenAIStatus;
  last4: string | null;
  /** The user's model override; null = the server default (OPENAI_MODEL). */
  model: string | null;
}

export interface GarminConnection {
  status: GarminStatus;
  last4: string | null;
  key_expires_at: IsoDate | null;
  days_left: number | null;
  last_sync_at: IsoDateTime | null;
  last_error: string | null;
}

export interface Connections {
  openai: OpenAIConnection;
  garmin: GarminConnection;
}

export interface Me {
  user: MeUser;
  connections: Connections;
}

/**
 * `POST /me/reset`. `start_over` keeps the account, keys and Garmin data (200 + `Me`);
 * `delete_all` removes everything incl. the account (204; afterwards /me is 403 start_bot_first).
 */
export type ResetScope = 'start_over' | 'delete_all';
export interface ResetRequest {
  scope: ResetScope;
}

export type SettingsPatch = Partial<
  Pick<
    MeUser,
    'language' | 'timezone' | 'morning_time' | 'weekly_summary_enabled' | 'weekly_summary_time'
  >
>;

export interface PutOpenAIRequest {
  /** 8..512 chars after trimming. */
  api_key: string;
  /** 1..64 chars; omit to use the server default. Required when the server has none. */
  model?: string;
}
export interface PutOpenAIResponse {
  status: 'valid';
  last4: string;
  model: string | null;
}

export interface PutGarminRequest {
  /** 8..512 chars after trimming. */
  api_key: string;
  /** Must not be before today in the user's time zone. */
  key_expires_at: IsoDate;
}
export interface PutGarminResponse {
  status: 'valid';
  last4: string;
  key_expires_at: IsoDate;
}

export type JobId = number;
/** `JobOut.kind` is typed `str` on the wire; the values are db.models.JobKind. */
export type JobKind =
  | 'garmin_sync'
  | 'activity_import'
  | 'document'
  | 'morning'
  | 'post_workout_review'
  | 'weekly'
  | 'key_expiry'
  | 'onboarding_advance'
  | 'constraints_extract';
export type JobStatus = 'queued' | 'running' | 'done' | 'failed';

export interface JobAccepted {
  job_id: JobId;
}
export type UploadKind = Extract<JobKind, 'activity_import' | 'document'>;

export interface UploadAccepted {
  job_id: JobId;
  kind: UploadKind;
}
export interface Job {
  id: JobId;
  kind: JobKind;
  status: JobStatus;
  last_error: string | null;
}

// --- profile -----------------------------------------------------------

/** `profiles.data` (schemas.ProfileDataPatch). `skipped` is lifted out into Profile.skipped. */
export interface ProfileData {
  age?: number | null;
  sex?: string | null;
  height_cm?: number | null;
  weight_kg?: number | null;
  sports?: string[] | null;
  experience?: string | null;
  weekly_volume?: { hours?: number | null; km?: number | null } | null;
  availability?: {
    days?: string[] | null;
    minutes?: number | null;
    preferred_time?: string | null;
  } | null;
  equipment?: string[] | null;
  location?: string | null;
}

export interface ProfileHealth {
  injuries: string | null;
  health_issues: string | null;
  medications: string | null;
  preferences: string | null;
}

export interface Profile {
  data: ProfileData;
  health: ProfileHealth;
  skipped: string[];
}

/** Shallow merge of `data` and `health`; `skipped` replaces the list. `null` clears a field. */
export interface ProfilePatch {
  data?: ProfileData;
  health?: Partial<ProfileHealth>;
  skipped?: string[];
}

export type ConstraintKind =
  | 'max_hr_zone'
  | 'max_hr_bpm'
  | 'max_rpe'
  | 'max_session_min'
  | 'no_impact'
  | 'avoid_tag'
  | 'avoid_exercise'
  | 'no_training';

export type JsonValue =
  string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

export type ConstraintSource = 'profile' | 'document' | 'chat' | 'manual';

export interface HealthConstraint {
  id: number;
  kind: ConstraintKind;
  value: JsonValue;
  description: string;
  source: ConstraintSource;
  active: boolean;
}

// --- goals and plan ----------------------------------------------------

export interface GoalTarget {
  distance_km?: number | null;
  target_time_s?: number | null;
  event_date?: IsoDate | null;
  metric?: string | null;
}

export type GoalStatus = 'draft' | 'proposed' | 'active' | 'archived';

/** domain/goals.py: what the coach stores after assessing a goal. */
export interface GoalAssessment {
  realistic: boolean;
  reason: string;
  adjusted_target: GoalTarget | null;
  adjusted_description: string | null;
}

export interface Goal {
  id: number;
  status: GoalStatus;
  sport: string;
  description: string;
  /** `{}` when the coach could not parse a target. */
  target: GoalTarget;
  assessment: GoalAssessment | null;
}

export type SessionType =
  'easy' | 'long' | 'interval' | 'tempo' | 'strength' | 'mobility' | 'rest' | 'cross';

export type ExerciseTag =
  | 'impact'
  | 'spinal_load'
  | 'overhead'
  | 'jumping'
  | 'high_intensity'
  | 'heavy_lifting'
  | 'balance';

export interface Exercise {
  exercise_key: string;
  name: string;
  sets: number | null;
  reps: number | null;
  duration_s: number | null;
  rest_s: number | null;
  load_hint: string | null;
  tags: ExerciseTag[];
}

export interface SessionBlock {
  kind: 'warmup' | 'main' | 'cooldown';
  description: string;
  repeats: number | null;
  exercises: Exercise[];
}

export interface Session {
  date: IsoDate;
  sport: string;
  type: SessionType;
  title: string;
  duration_min: number;
  intensity: {
    hr_zone: number | null;
    pace_min_km: { from: number; to: number } | null;
    rpe: number | null;
  };
  blocks: SessionBlock[];
  why: string;
}

export type PlanSessionStatus = 'planned' | 'done' | 'skipped' | 'modified';

export interface PlanSessionItem {
  id: number;
  date: IsoDate;
  status: PlanSessionStatus;
  session: Session;
}

// --- metrics -----------------------------------------------------------

export interface DailyMetric {
  date: IsoDate;
  sleep_h: number | null;
  sleep_score: number | null;
  hrv_avg: number | null;
  hrv_status: string | null;
  bb_max: number | null;
  bb_min: number | null;
  resting_hr: number | null;
  stress_avg: number | null;
  steps: number | null;
  vo2max: number | null;
  weight_kg: number | null;
}

export interface WeeklyLoad {
  week_start: IsoDate;
  duration_min: number;
  distance_km: number;
  sessions: number;
  training_load: number | null;
}

export interface ActivitySummary {
  id: number;
  start_time: IsoDateTime;
  sport: string;
  duration_s: number | null;
  distance_m: number | null;
  avg_hr: number | null;
  training_load: number | null;
}

export type ReadinessLabel = 'high' | 'moderate' | 'low' | 'unknown';

export type FactorEffect = 'positive' | 'neutral' | 'negative';

/** Names produced by domain/readiness.py. */
export type ReadinessFactorName =
  'hrv' | 'sleep_h' | 'sleep_score' | 'body_battery' | 'resting_hr' | 'checkin' | 'pain';

export interface ReadinessFactor {
  /** One of ReadinessFactorName today; typed as string so a new factor still renders. */
  name: ReadinessFactorName | (string & {});
  value: number | string | null;
  baseline: number | string | null;
  effect: FactorEffect;
}

export interface Readiness {
  date: IsoDate;
  score: number | null;
  label: ReadinessLabel;
  factors: ReadinessFactor[];
}

// --- errors ------------------------------------------------------------

/** api/errors.py ErrorCode, with the HTTP status each one comes with. */
export type ApiErrorCode =
  | 'unauthorized' // 401
  | 'not_allowed' // 403
  | 'start_bot_first' // 403
  | 'not_found' // 404
  | 'method_not_allowed' // 405
  | 'garmin_not_connected' // 409
  | 'payload_too_large' // 413
  | 'validation_error' // 422
  | 'invalid_key' // 422
  | 'internal_error' // 500
  | 'upstream_unavailable' // 502
  // Outside the enum: Starlette's fallback for other 4xx, and /healthz when the DB is down (503).
  | 'bad_request'
  | 'db_unavailable';

/** GET /healthz (unauthenticated). */
export interface Healthz {
  status: 'ok';
}

/**
 * Body of every non-2xx response. `fields` only accompanies validation_error; its keys are
 * dotted paths without the location prefix ("data.age", "from", "file").
 */
export interface ApiErrorBody {
  error: {
    code: ApiErrorCode | string;
    message: string;
    fields?: Record<string, string>;
  };
}
