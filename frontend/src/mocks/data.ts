// Fixture data for the msw mocks. Shapes follow src/api/types.ts (= the §4 contract);
// src/api/contract.test.ts validates every mock response against the backend's OpenAPI snapshot.
import type {
  ActivitySummary,
  DailyMetric,
  Goal,
  HealthConstraint,
  Me,
  PlanSessionItem,
  Profile,
  Readiness,
  Session,
  WeeklyLoad,
} from '../api/types';
import { addDays, startOfWeek, toIsoDate, today } from '../lib/dates';

export function makeMe(overrides: Partial<Me['user']> = {}): Me {
  return {
    user: {
      telegram_id: 1001,
      first_name: 'Alex',
      language: 'en',
      timezone: 'Europe/Berlin',
      morning_time: '07:00',
      weekly_summary_enabled: true,
      weekly_summary_time: '19:00',
      onboarding_state: 'active',
      training_hold: false,
      ...overrides,
    },
    connections: {
      openai: { status: 'valid', last4: 'a1B2', model: null },
      garmin: {
        status: 'valid',
        last4: 'x9Y8',
        key_expires_at: toIsoDate(addDays(today(), 5)),
        days_left: 5,
        last_sync_at: new Date(Date.now() - 45 * 60_000).toISOString(),
        last_error: null,
      },
    },
  };
}

export function makeProfile(): Profile {
  return {
    data: {
      age: 34,
      sex: 'male',
      height_cm: 180,
      weight_kg: 76.5,
      sports: ['running', 'strength'],
      experience: '3 years of running',
      weekly_volume: { hours: 5, km: 30 },
      availability: { days: ['tue', 'thu', 'sat', 'sun'], minutes: 60, preferred_time: 'morning' },
      equipment: ['dumbbells', 'pull-up bar'],
      location: 'park and home',
    },
    health: {
      injuries: 'Left knee pain after long runs (2024)',
      health_issues: null,
      medications: null,
      preferences: 'No treadmill',
    },
    skipped: [],
  };
}

export function makeConstraints(): HealthConstraint[] {
  return [
    {
      id: 1,
      kind: 'max_session_min',
      value: { minutes: 90 },
      description: 'Sessions up to 90 minutes (knee)',
      source: 'profile',
      active: true,
    },
    {
      id: 2,
      kind: 'avoid_tag',
      value: { tag: 'jumping' },
      description: 'No jumping exercises',
      source: 'document',
      active: true,
    },
  ];
}

export function makeGoal(): Goal {
  return {
    id: 7,
    status: 'active',
    sport: 'running',
    description: 'Half marathon under 1:50',
    target: {
      distance_km: 21.1,
      target_time_s: 6600,
      event_date: toIsoDate(addDays(today(), 70)),
      metric: null,
    },
    assessment: {
      realistic: true,
      reason: 'Current 10 km pace supports it.',
      adjusted_target: null,
      adjusted_description: null,
    },
  };
}

function session(date: string, type: Session['type'], title: string, minutes: number): Session {
  const isStrength = type === 'strength';
  return {
    date,
    sport: isStrength ? 'strength' : 'running',
    type,
    title,
    duration_min: minutes,
    intensity: {
      hr_zone: type === 'easy' || type === 'long' ? 2 : type === 'interval' ? 4 : null,
      pace_min_km: type === 'easy' ? { from: 5.75, to: 6.25 } : null,
      rpe: isStrength ? 6 : null,
    },
    blocks: isStrength
      ? [
          { kind: 'warmup', description: '5 min easy mobility', repeats: null, exercises: [] },
          {
            kind: 'main',
            description: '3 rounds',
            repeats: 3,
            exercises: [
              {
                exercise_key: 'goblet_squat',
                name: 'Goblet squat',
                sets: 3,
                reps: 10,
                duration_s: null,
                rest_s: 60,
                load_hint: '12–16 kg',
                tags: [],
              },
              {
                exercise_key: 'plank',
                name: 'Plank',
                sets: 3,
                reps: null,
                duration_s: 40,
                rest_s: 30,
                load_hint: null,
                tags: [],
              },
            ],
          },
        ]
      : [
          { kind: 'warmup', description: '10 min very easy', repeats: null, exercises: [] },
          { kind: 'main', description: `${minutes - 15} min steady`, repeats: null, exercises: [] },
          { kind: 'cooldown', description: '5 min walk', repeats: null, exercises: [] },
        ],
    why: isStrength
      ? 'Stronger hips and core protect the knee on long runs.'
      : 'Builds aerobic base without stressing the knee.',
  };
}

/** Sessions on Tue/Thu/Sat/Sun for the 6 weeks starting with the current one. */
export function makePlanSessions(): PlanSessionItem[] {
  const monday = startOfWeek(today());
  const todayIso = toIsoDate(today());
  const items: PlanSessionItem[] = [];
  let id = 100;
  for (let week = -1; week < 5; week += 1) {
    const base = addDays(monday, week * 7);
    const days: [number, Session['type'], string, number][] = [
      [1, 'easy', 'Easy run', 45],
      [3, 'strength', 'Strength: legs and core', 40],
      [5, 'interval', 'Intervals 5 × 3 min', 50],
      [6, 'long', 'Long run', 80],
    ];
    for (const [offset, type, title, minutes] of days) {
      const date = toIsoDate(addDays(base, offset));
      items.push({
        id: id++,
        date,
        status: date < todayIso ? 'done' : 'planned',
        session: session(date, type, title, minutes),
      });
    }
  }
  // Always have something today so the dashboard shows a session.
  if (!items.some((item) => item.date === todayIso)) {
    items.push({
      id: id++,
      date: todayIso,
      status: 'planned',
      session: session(todayIso, 'easy', 'Easy run', 40),
    });
  }
  return items;
}

/** 180 days of metrics with realistic gaps (nulls) so charts show breaks. */
export function makeDailyMetrics(): DailyMetric[] {
  const rows: DailyMetric[] = [];
  for (let i = 179; i >= 0; i -= 1) {
    const date = toIsoDate(addDays(today(), -i));
    const wave = Math.sin(i / 5);
    const gap = i % 13 === 0;
    rows.push({
      date,
      sleep_h: gap ? null : Math.round((7.2 + wave * 0.8) * 10) / 10,
      sleep_score: gap ? null : Math.round(78 + wave * 10),
      hrv_avg: gap ? null : Math.round(62 + wave * 8),
      hrv_status: gap ? null : 'BALANCED',
      bb_max: gap ? null : Math.round(80 + wave * 12),
      bb_min: gap ? null : Math.round(20 + wave * 8),
      resting_hr: gap ? null : Math.round(52 - wave * 3),
      stress_avg: gap ? null : Math.round(30 + wave * 6),
      steps: gap ? null : Math.round(9000 + wave * 2500),
      vo2max: 52,
      weight_kg: i % 7 === 0 ? 76.5 : null,
    });
  }
  return rows;
}

export function makeWeeklyLoad(weeks: number): WeeklyLoad[] {
  const monday = startOfWeek(today());
  return Array.from({ length: weeks }, (_, idx) => {
    const i = weeks - 1 - idx;
    return {
      week_start: toIsoDate(addDays(monday, -i * 7)),
      duration_min: 240 + ((idx * 37) % 120),
      distance_km: 28 + ((idx * 5) % 14),
      sessions: 4,
      training_load: idx % 5 === 0 ? null : 300 + ((idx * 53) % 150),
    };
  });
}

export function makeActivities(): ActivitySummary[] {
  return [
    {
      id: 501,
      start_time: addDays(new Date(), -1).toISOString(),
      sport: 'running',
      duration_s: 2820,
      distance_m: 8120,
      avg_hr: 142,
      training_load: 96,
    },
    {
      id: 500,
      start_time: addDays(new Date(), -3).toISOString(),
      sport: 'strength_training',
      duration_s: 2400,
      distance_m: null,
      avg_hr: 112,
      training_load: 41,
    },
  ];
}

export function makeReadiness(): Readiness {
  return {
    date: toIsoDate(today()),
    score: 72,
    label: 'moderate',
    factors: [
      { name: 'hrv', value: 58, baseline: 63, effect: 'negative' },
      { name: 'sleep_h', value: 6.4, baseline: null, effect: 'neutral' },
      { name: 'body_battery', value: 84, baseline: null, effect: 'positive' },
      { name: 'resting_hr', value: 51, baseline: 52, effect: 'neutral' },
    ],
  };
}
