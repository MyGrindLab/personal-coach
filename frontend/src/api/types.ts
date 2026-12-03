// Mirror of the /api/v1 contract (docs/mvp-design.md §4) and the plan schema (§5.6).
// The backend's Pydantic models in backend/src/app/api/schemas.py are the other half.
// Any drift between the two is a bug.

export type Language = 'en' | 'ru';

/** "HH:MM" */
export type TimeOfDay = string;
/** "YYYY-MM-DD" */
export type IsoDate = string;
/** ISO 8601 date-time */
export type IsoDateTime = string;

export type OnboardingState =
  | 'NEW'
  | 'LANGUAGE'
  | 'DISCLAIMER'
  | 'PROFILE'
  | 'HEALTH'
  | 'CONNECT'
  | 'GOAL'
  | 'GOAL_CONFIRM'
  | 'DOCS'
  | 'PLAN_PROPOSED'
  | 'ACTIVE';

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

export interface Me {
  user: MeUser;
  connections: { openai: OpenAIConnection; garmin: GarminConnection };
}

export type SettingsPatch = Partial<
  Pick<
    MeUser,
    'language' | 'timezone' | 'morning_time' | 'weekly_summary_enabled' | 'weekly_summary_time'
  >
>;

export interface PutOpenAIRequest {
  api_key: string;
  model?: string;
}
export interface PutOpenAIResponse {
  status: 'valid';
  last4: string;
  model: string | null;
}

export interface PutGarminRequest {
  api_key: string;
  key_expires_at: IsoDate;
}
export interface PutGarminResponse {
  status: 'valid';
  last4: string;
  key_expires_at: IsoDate;
}

export type JobId = number;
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
export interface UploadAccepted {
  job_id: JobId;
  kind: 'activity_import' | 'document';
}
export interface Job {
  id: JobId;
  kind: JobKind;
  status: JobStatus;
  last_error: string | null;
}

// --- profile -----------------------------------------------------------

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
  skipped?: string[] | null;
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

export interface ProfilePatch {
  data?: Partial<ProfileData>;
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

export interface HealthConstraint {
  id: number;
  kind: ConstraintKind;
  value: JsonValue;
  description: string;
  source: 'profile' | 'document' | 'chat' | 'manual';
  active: boolean;
}

// --- goals and plan ----------------------------------------------------

export interface GoalTarget {
  distance_km?: number | null;
  target_time_s?: number | null;
  event_date?: IsoDate | null;
  metric?: string | null;
}

export interface Goal {
  id: number;
  status: 'draft' | 'proposed' | 'active' | 'archived';
  sport: string;
  description: string;
  target: GoalTarget;
  assessment: {
    realistic: boolean;
    reason: string;
    adjusted_target: GoalTarget | null;
  } | null;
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

export interface ReadinessFactor {
  name: string;
  value: number | string | null;
  baseline: number | string | null;
  effect: string;
}

export interface Readiness {
  date: IsoDate;
  score: number | null;
  label: ReadinessLabel;
  factors: ReadinessFactor[];
}

// --- errors ------------------------------------------------------------

export type ApiErrorCode =
  | 'unauthorized'
  | 'not_allowed'
  | 'start_bot_first'
  | 'not_found'
  | 'garmin_not_connected'
  | 'validation_error'
  | 'invalid_key'
  | 'payload_too_large'
  | 'upstream_unavailable';

/** Body of every non-2xx response. `fields` only accompanies validation_error. */
export interface ApiErrorBody {
  error: {
    code: ApiErrorCode | string;
    message: string;
    fields?: Record<string, string>;
  };
}
