import type { IsoDate } from '../api/types';
import { addDays, parseIsoDate, toIsoDate } from './dates';

/** Validity periods Garmin offers when you create a Personal API token. */
export const GARMIN_VALIDITY_DAYS = [30, 90, 180, 365] as const;
export type GarminValidityDays = (typeof GARMIN_VALIDITY_DAYS)[number];

/** key_expires_at = creation date + validity period. Null for an invalid date. */
export function computeKeyExpiry(createdOn: IsoDate, validityDays: number): IsoDate | null {
  const created = parseIsoDate(createdOn);
  if (!created) return null;
  return toIsoDate(addDays(created, validityDays));
}

/** Backend `ApiKey`: 8..512 characters after trimming. */
export const API_KEY_MIN_LENGTH = 8;
export const API_KEY_MAX_LENGTH = 512;

export type GarminFormError =
  'key_required' | 'key_too_short' | 'date_invalid' | 'date_in_future' | 'already_expired';

export interface GarminFormInput {
  apiKey: string;
  createdOn: IsoDate;
  validityDays: number;
}

/** Returns field errors; empty object means the form can be sent. */
export function validateGarminForm(
  input: GarminFormInput,
  now: Date,
): Partial<Record<'apiKey' | 'createdOn', GarminFormError>> {
  const errors: Partial<Record<'apiKey' | 'createdOn', GarminFormError>> = {};
  const key = input.apiKey.trim();
  if (key.length === 0) errors.apiKey = 'key_required';
  else if (key.length < API_KEY_MIN_LENGTH) errors.apiKey = 'key_too_short';

  const created = parseIsoDate(input.createdOn);
  const todayIso = toIsoDate(now);
  if (!created) {
    errors.createdOn = 'date_invalid';
  } else if (input.createdOn > todayIso) {
    errors.createdOn = 'date_in_future';
  } else {
    const expiry = computeKeyExpiry(input.createdOn, input.validityDays);
    if (expiry !== null && expiry <= todayIso) errors.createdOn = 'already_expired';
  }
  return errors;
}

export type OpenAIFormError = 'key_required' | 'key_format';

/** OpenAI secret keys start with "sk-" (incl. "sk-proj-") and contain no spaces. */
export function validateOpenAIKey(apiKey: string): OpenAIFormError | null {
  const key = apiKey.trim();
  if (key.length === 0) return 'key_required';
  if (!key.startsWith('sk-') || /\s/.test(key) || key.length < 20) return 'key_format';
  return null;
}
