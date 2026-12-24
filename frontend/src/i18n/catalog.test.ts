import { describe, expect, it } from 'vitest';
import en from './en.json';
import ru from './ru.json';
import { KNOWN_ERROR_CODES } from './errors';

type Tree = { [key: string]: string | Tree };

function flatten(node: Tree, prefix = ''): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(node)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (typeof value === 'string') out[path] = value;
    else Object.assign(out, flatten(value, path));
  }
  return out;
}

const EN = flatten(en as Tree);
const RU = flatten(ru as Tree);
const PLURAL = /_(zero|one|two|few|many|other)$/;
const EN_FORMS = ['one', 'other'];
const RU_FORMS = ['one', 'few', 'many', 'other'];

/** Group `x_one`, `x_few`... under `x`; plain keys map to themselves with form null. */
function groups(flat: Record<string, string>): Map<string, Map<string | null, string>> {
  const map = new Map<string, Map<string | null, string>>();
  for (const [key, value] of Object.entries(flat)) {
    const match = PLURAL.exec(key);
    const base = match ? key.slice(0, match.index) : key;
    const form = match ? (match[1] ?? null) : null;
    if (!map.has(base)) map.set(base, new Map());
    map.get(base)?.set(form, value);
  }
  return map;
}

function placeholders(text: string): string[] {
  return [...text.matchAll(/\{\{\s*([\w.]+)\s*\}\}/g)].map((m) => m[1] ?? '').sort();
}

const EN_G = groups(EN);
const RU_G = groups(RU);

describe('i18n catalogs: RU/EN parity', () => {
  it('have the same keys (plural forms aside)', () => {
    const onlyEn = [...EN_G.keys()].filter((k) => !RU_G.has(k));
    const onlyRu = [...RU_G.keys()].filter((k) => !EN_G.has(k));
    expect({ onlyEn, onlyRu }).toEqual({ onlyEn: [], onlyRu: [] });
  });

  it('use plural forms on the same keys, with every form each language needs', () => {
    const problems: string[] = [];
    for (const [base, forms] of EN_G) {
      const ruForms = RU_G.get(base);
      if (!ruForms) continue;
      const enPlural = !forms.has(null);
      const ruPlural = !ruForms.has(null);
      if (enPlural !== ruPlural) problems.push(`${base}: plural in one language only`);
      if (enPlural) {
        for (const f of EN_FORMS) if (!forms.has(f)) problems.push(`en ${base}_${f} missing`);
        for (const f of RU_FORMS) if (!ruForms.has(f)) problems.push(`ru ${base}_${f} missing`);
      }
    }
    expect(problems).toEqual([]);
  });

  // Regression T10-2: EN had a single "{{count}} days" string, so count=1 rendered "1 days".
  it('EN day counts have plural forms (no "1 days")', () => {
    for (const base of ['connect.garmin.days', 'charts.days']) {
      expect(EN[`${base}_one`]).toBe('{{count}} day');
      expect(EN[`${base}_other`]).toBe('{{count}} days');
    }
  });

  it('keep the same {{placeholders}} in every form of every key', () => {
    const problems: string[] = [];
    for (const [base, enForms] of EN_G) {
      const ruForms = RU_G.get(base);
      if (!ruForms) continue;
      const reference = placeholders([...enForms.values()][0] ?? '');
      for (const [lang, forms] of [
        ['en', enForms],
        ['ru', ruForms],
      ] as const) {
        for (const [form, text] of forms) {
          // `count` may be absent from a singular form that spells the number out
          const got = placeholders(text).filter((p) => p !== 'count');
          const want = reference.filter((p) => p !== 'count');
          if (got.join() !== want.join()) problems.push(`${lang} ${base}_${form}: ${got}`);
        }
      }
    }
    expect(problems).toEqual([]);
  });

  it('have no empty strings', () => {
    const empty = [...Object.entries(EN), ...Object.entries(RU)]
      .filter(([, v]) => v.trim() === '')
      .map(([k]) => k);
    expect(empty).toEqual([]);
  });

  it('RU values are actually Russian (Cyrillic) unless a brand or a number', () => {
    const brandKeys = ['charts.bodyBattery', 'readiness.factor.body_battery']; // Garmin product name
    const allowedSame = /^[\W\d_]*$|^(OK|HRV|VO2max|Garmin|OpenAI|Telegram|GPX|FIT|TCX|CSV|ZIP)$/;
    const suspicious = Object.entries(RU)
      .filter(([key]) => !key.startsWith('language.') && !key.startsWith('languages.'))
      .filter(([key]) => !brandKeys.includes(key))
      .filter(([key, text]) => {
        const cleaned = text.replace(/\{\{[^}]*\}\}/g, '').trim();
        if (/[а-яё]/i.test(cleaned)) return false;
        if (!/[A-Za-z]{4,}/.test(cleaned)) return false;
        return EN[key] === text && !allowedSame.test(cleaned);
      })
      .map(([key]) => key);
    expect(suspicious).toEqual([]);
  });

  it('EN values contain no Cyrillic outside language names', () => {
    const leaked = Object.entries(EN)
      .filter(([key, text]) => /[а-яё]/i.test(text) && !/language/i.test(key))
      .map(([key]) => key);
    expect(leaked).toEqual([]);
  });
});

describe('i18n catalogs: keys used by the code exist', () => {
  const sources = import.meta.glob<string>(['/src/**/*.ts', '/src/**/*.tsx', '!/src/**/*.test.*'], {
    query: '?raw',
    import: 'default',
    eager: true,
  });

  function has(base: string): boolean {
    return EN_G.has(base) && RU_G.has(base);
  }

  it('scans a meaningful number of t() calls', () => {
    const calls = Object.values(sources).flatMap((s) => [...s.matchAll(/\bt\(\s*'([\w.]+)'/g)]);
    expect(calls.length).toBeGreaterThan(40);
  });

  it('every literal t("key") exists in en and ru', () => {
    const missing: string[] = [];
    for (const [file, source] of Object.entries(sources)) {
      for (const m of source.matchAll(/\bt\(\s*'([\w.]+)'/g)) {
        if (!has(m[1] ?? '')) missing.push(`${file}: ${m[1]}`);
      }
    }
    expect(missing).toEqual([]);
  });

  it('every dynamic t(`prefix.${x}`) family exists, for each value x can take', () => {
    const families: Record<string, string[]> = {
      'status.': ['missing', 'valid', 'invalid', 'expired'],
      'errors.': [...KNOWN_ERROR_CODES, 'unknown'],
      'upload.job.': ['queued', 'running', 'doneActivity', 'doneDocument', 'failed'],
      'plan.type.': ['easy', 'long', 'interval', 'tempo', 'strength', 'mobility', 'rest', 'cross'],
      'plan.status.': ['planned', 'done', 'skipped', 'modified'],
      'plan.block.': ['warmup', 'main', 'cooldown'],
      'dashboard.readiness.label.': ['high', 'moderate', 'low', 'unknown'],
      'readiness.factor.': [
        'hrv',
        'sleep_h',
        'sleep_score',
        'body_battery',
        'resting_hr',
        'checkin',
        'pain',
      ],
      'readiness.effect.': ['positive', 'neutral', 'negative'],
      'profile.source.': ['profile', 'document', 'chat', 'manual'],
      'profile.weekdays.': ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'],
    };
    const used = new Set<string>();
    for (const source of Object.values(sources)) {
      for (const m of source.matchAll(/\bt\(\s*`([\w.]+\.)\$\{/g)) used.add(m[1] ?? '');
    }
    // every dynamic family in the code is one we enumerate here (a new one must be added)
    expect([...used].filter((p) => !(p in families))).toEqual([]);
    const missing = Object.entries(families).flatMap(([prefix, values]) =>
      values.filter((v) => !has(prefix + v)).map((v) => prefix + v),
    );
    expect(missing).toEqual([]);
  });
});
