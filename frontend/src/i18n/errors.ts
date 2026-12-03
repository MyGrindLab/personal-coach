import type { TFunction } from 'i18next';
import { isApiError } from '../api/client';

const KNOWN_CODES = new Set([
  'unauthorized',
  'not_allowed',
  'start_bot_first',
  'not_found',
  'garmin_not_connected',
  'validation_error',
  'invalid_key',
  'payload_too_large',
  'upstream_unavailable',
  'network_error',
  'bad_response',
]);

/** Short, localized, user-facing text for any error thrown by the API layer. */
export function errorText(t: TFunction, error: unknown): string {
  if (isApiError(error) && KNOWN_CODES.has(error.code)) return t(`errors.${error.code}`);
  return t('errors.unknown');
}
