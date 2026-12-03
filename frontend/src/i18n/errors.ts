import type { TFunction } from 'i18next';
import { isApiError, type ClientErrorCode } from '../api/client';
import type { ApiErrorCode } from '../api/types';

// Every API error code (types.ApiErrorCode) plus the client-side ones (client.ClientErrorCode).
// The `satisfies` keeps this list in step with the types; en/ru need an `errors.<code>` string.
const CODES = [
  'unauthorized',
  'not_allowed',
  'start_bot_first',
  'not_found',
  'method_not_allowed',
  'garmin_not_connected',
  'payload_too_large',
  'validation_error',
  'invalid_key',
  'internal_error',
  'upstream_unavailable',
  'bad_request',
  'db_unavailable',
  'network_error',
  'bad_response',
] as const satisfies readonly (ApiErrorCode | ClientErrorCode)[];

type MissingCode = Exclude<ApiErrorCode | ClientErrorCode, (typeof CODES)[number]>;
// Compile-time: fails if a code is added to the types but not to CODES.
const _allCodesListed: [MissingCode] extends [never] ? true : MissingCode = true;
void _allCodesListed;

export const KNOWN_ERROR_CODES: ReadonlySet<string> = new Set(CODES);

/** Short, localized, user-facing text for any error thrown by the API layer. */
export function errorText(t: TFunction, error: unknown): string {
  if (isApiError(error) && KNOWN_ERROR_CODES.has(error.code)) return t(`errors.${error.code}`);
  return t('errors.unknown');
}
