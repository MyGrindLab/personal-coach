import type { Profile, ProfileHealth, ProfilePatch } from '../../api/types';

export const WEEKDAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const;

const NUMBER_FIELDS = ['age', 'height_cm', 'weight_kg', 'hours', 'km', 'minutes'] as const;
export type NumberField = (typeof NUMBER_FIELDS)[number];

/** Everything the form edits, as the raw strings the inputs hold. */
export interface ProfileFormValues {
  age: string;
  sex: string;
  height_cm: string;
  weight_kg: string;
  sports: string;
  experience: string;
  hours: string;
  km: string;
  days: string[];
  minutes: string;
  preferred_time: string;
  equipment: string;
  location: string;
  health: Record<keyof ProfileHealth, string>;
}

const str = (v: number | string | null | undefined) =>
  v === null || v === undefined ? '' : String(v);
const list = (v: string[] | null | undefined) => (v ?? []).join(', ');

export function toFormValues(profile: Profile): ProfileFormValues {
  const d = profile.data;
  return {
    age: str(d.age),
    sex: str(d.sex),
    height_cm: str(d.height_cm),
    weight_kg: str(d.weight_kg),
    sports: list(d.sports),
    experience: str(d.experience),
    hours: str(d.weekly_volume?.hours),
    km: str(d.weekly_volume?.km),
    days: d.availability?.days ?? [],
    minutes: str(d.availability?.minutes),
    preferred_time: str(d.availability?.preferred_time),
    equipment: list(d.equipment),
    location: str(d.location),
    health: {
      injuries: str(profile.health.injuries),
      health_issues: str(profile.health.health_issues),
      medications: str(profile.health.medications),
      preferences: str(profile.health.preferences),
    },
  };
}

function parseNumber(raw: string): number | null | 'invalid' {
  const trimmed = raw.trim().replace(',', '.');
  if (trimmed === '') return null;
  const value = Number(trimmed);
  return Number.isFinite(value) && value >= 0 ? value : 'invalid';
}

const parseList = (raw: string) =>
  raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);

const textOrNull = (raw: string) => (raw.trim() === '' ? null : raw.trim());

export type ProfileFormResult =
  { ok: true; patch: ProfilePatch } | { ok: false; invalid: NumberField[] };

/** Validates numbers and builds the PATCH /profile body. Empty fields become null. */
export function toPatch(values: ProfileFormValues): ProfileFormResult {
  const numbers = {} as Record<NumberField, number | null>;
  const invalid: NumberField[] = [];
  for (const field of NUMBER_FIELDS) {
    const parsed = parseNumber(values[field]);
    if (parsed === 'invalid') invalid.push(field);
    else numbers[field] = parsed;
  }
  if (invalid.length > 0) return { ok: false, invalid };

  return {
    ok: true,
    patch: {
      data: {
        age: numbers.age,
        sex: textOrNull(values.sex),
        height_cm: numbers.height_cm,
        weight_kg: numbers.weight_kg,
        sports: parseList(values.sports),
        experience: textOrNull(values.experience),
        weekly_volume: { hours: numbers.hours, km: numbers.km },
        availability: {
          days: values.days,
          minutes: numbers.minutes,
          preferred_time: textOrNull(values.preferred_time),
        },
        equipment: parseList(values.equipment),
        location: textOrNull(values.location),
      },
      health: {
        injuries: textOrNull(values.health.injuries),
        health_issues: textOrNull(values.health.health_issues),
        medications: textOrNull(values.health.medications),
        preferences: textOrNull(values.health.preferences),
      },
    },
  };
}
