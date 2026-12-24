/** The device's IANA time zone, e.g. "Europe/Berlin". */
export function detectTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

/** All IANA zones the runtime knows, always including `extra` (e.g. the saved value). */
export function timeZoneOptions(...extra: string[]): string[] {
  let zones: string[] = [];
  const intl = Intl as typeof Intl & { supportedValuesOf?: (key: 'timeZone') => string[] };
  if (typeof intl.supportedValuesOf === 'function') {
    try {
      zones = intl.supportedValuesOf('timeZone');
    } catch {
      zones = [];
    }
  }
  return Array.from(new Set(['UTC', ...zones, ...extra.filter(Boolean)])).sort();
}
