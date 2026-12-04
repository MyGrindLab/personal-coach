import { describe, expect, it } from 'vitest';
import { computeKeyExpiry, validateGarminForm, validateOpenAIKey } from './keys';

const NOW = new Date(2026, 0, 20); // 20 Jan 2026, local time

describe('computeKeyExpiry', () => {
  it.each([
    ['2026-01-10', 30, '2026-02-09'],
    ['2026-01-10', 90, '2026-04-10'],
    ['2026-01-10', 180, '2026-07-09'],
    ['2026-01-10', 365, '2027-01-10'],
    ['2024-02-29', 365, '2025-02-28'],
  ])('%s + %i days = %s', (created, days, expected) => {
    expect(computeKeyExpiry(created, days)).toBe(expected);
  });

  it('returns null for an invalid date', () => {
    expect(computeKeyExpiry('2026-02-31', 30)).toBeNull();
    expect(computeKeyExpiry('', 30)).toBeNull();
  });
});

describe('validateGarminForm', () => {
  const ok = { apiKey: 'garmin-key-1234', createdOn: '2026-01-19', validityDays: 90 };

  it('accepts a fresh key', () => {
    expect(validateGarminForm(ok, NOW)).toEqual({});
  });
  it('requires a key', () => {
    expect(validateGarminForm({ ...ok, apiKey: '   ' }, NOW)).toEqual({ apiKey: 'key_required' });
  });
  it('rejects a key shorter than the API minimum (8)', () => {
    expect(validateGarminForm({ ...ok, apiKey: ' abc1234 ' }, NOW)).toEqual({
      apiKey: 'key_too_short',
    });
    expect(validateGarminForm({ ...ok, apiKey: 'abcd1234' }, NOW)).toEqual({});
  });
  it('rejects a creation date in the future', () => {
    expect(validateGarminForm({ ...ok, createdOn: '2026-01-21' }, NOW).createdOn).toBe(
      'date_in_future',
    );
  });
  it('rejects a key that has already expired', () => {
    expect(
      validateGarminForm({ ...ok, createdOn: '2025-12-01', validityDays: 30 }, NOW).createdOn,
    ).toBe('already_expired');
  });
  it('rejects a missing date', () => {
    expect(validateGarminForm({ ...ok, createdOn: '' }, NOW).createdOn).toBe('date_invalid');
  });
});

describe('validateOpenAIKey', () => {
  it.each([
    ['', 'key_required'],
    ['   ', 'key_required'],
    ['pk-1234567890abcdefghij', 'key_format'],
    ['sk-short', 'key_format'],
    ['sk-proj-abc def ghijklmnopqrstu', 'key_format'],
  ])('%j -> %s', (key, expected) => {
    expect(validateOpenAIKey(key)).toBe(expected);
  });

  it('accepts sk- and sk-proj- keys, trimming spaces', () => {
    expect(validateOpenAIKey('sk-1234567890abcdefghijkl')).toBeNull();
    expect(validateOpenAIKey('  sk-proj-1234567890abcdefghijkl  ')).toBeNull();
  });
});
