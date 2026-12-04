import { useMemo, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { useMe, useUpdateSettings } from '../api/hooks';
import type { Language, MeUser, SettingsPatch } from '../api/types';
import { Field } from '../components/Field';
import { StatusBadge } from '../components/StatusBadge';
import { errorText } from '../i18n/errors';
import { applyLanguage, LANGUAGES } from '../i18n';
import { detectTimeZone, timeZoneOptions } from '../lib/timezones';
import { hapticNotify } from '../telegram';
import { ResetSection } from './settings/ResetSection';

const LANGUAGE_NAMES: Record<Language, string> = { en: 'English', ru: 'Русский' };

type FormState = Required<SettingsPatch>;

function fromUser(user: MeUser): FormState {
  return {
    language: user.language,
    timezone: user.timezone,
    morning_time: user.morning_time,
    weekly_summary_enabled: user.weekly_summary_enabled,
    weekly_summary_time: user.weekly_summary_time,
  };
}

/** Only the fields that differ from what the server has. */
function diff(initial: FormState, current: FormState): SettingsPatch {
  const patch: SettingsPatch = {};
  (Object.keys(current) as (keyof FormState)[]).forEach((key) => {
    if (current[key] !== initial[key]) Object.assign(patch, { [key]: current[key] });
  });
  return patch;
}

function SettingsForm({ user }: { user: MeUser }) {
  const { t } = useTranslation();
  const initial = useMemo(() => fromUser(user), [user]);
  const [form, setForm] = useState<FormState>(initial);
  const save = useUpdateSettings();
  const detected = useMemo(detectTimeZone, []);
  const zones = useMemo(() => timeZoneOptions(user.timezone, detected), [user.timezone, detected]);
  const patch = diff(initial, form);
  const dirty = Object.keys(patch).length > 0;

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    save.reset();
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!dirty) return;
    save.mutate(patch, {
      onSuccess: (me) => {
        hapticNotify('success');
        setForm(fromUser(me.user));
        void applyLanguage(me.user.language);
      },
      onError: () => hapticNotify('error'),
    });
  };

  return (
    <form className="form" onSubmit={onSubmit}>
      <Field label={t('settings.language')}>
        {(props) => (
          <select
            {...props}
            value={form.language}
            onChange={(e) => set('language', e.target.value as Language)}
          >
            {LANGUAGES.map((lang) => (
              <option key={lang} value={lang}>
                {LANGUAGE_NAMES[lang]}
              </option>
            ))}
          </select>
        )}
      </Field>

      <Field label={t('settings.timezone')} hint={t('settings.timezoneDetected', { tz: detected })}>
        {(props) => (
          <div className="inline">
            <select
              {...props}
              value={form.timezone}
              onChange={(e) => set('timezone', e.target.value)}
            >
              {zones.map((zone) => (
                <option key={zone} value={zone}>
                  {zone}
                </option>
              ))}
            </select>
            {form.timezone !== detected && (
              <button
                type="button"
                className="button button--secondary"
                onClick={() => set('timezone', detected)}
              >
                {t('settings.useDetected')}
              </button>
            )}
          </div>
        )}
      </Field>

      <Field label={t('settings.morningTime')} hint={t('settings.morningHint')}>
        {(props) => (
          <input
            {...props}
            type="time"
            required
            value={form.morning_time}
            onChange={(e) => set('morning_time', e.target.value)}
          />
        )}
      </Field>

      <label className="switch">
        <input
          type="checkbox"
          role="switch"
          checked={form.weekly_summary_enabled}
          onChange={(e) => set('weekly_summary_enabled', e.target.checked)}
        />
        <span>{t('settings.weeklyEnabled')}</span>
      </label>

      {form.weekly_summary_enabled && (
        <Field label={t('settings.weeklyTime')}>
          {(props) => (
            <input
              {...props}
              type="time"
              required
              value={form.weekly_summary_time}
              onChange={(e) => set('weekly_summary_time', e.target.value)}
            />
          )}
        </Field>
      )}

      <button type="submit" className="button" disabled={!dirty || save.isPending}>
        {save.isPending ? t('common.saving') : t('common.save')}
      </button>
      <div aria-live="polite">
        {save.isSuccess && <p className="success">{t('settings.saved')}</p>}
        {save.error && <p className="field__error">{errorText(t, save.error)}</p>}
      </div>
    </form>
  );
}

export function SettingsPage() {
  const { t } = useTranslation();
  const me = useMe();
  if (!me.data) return null; // guaranteed by SessionGate
  const { openai, garmin } = me.data.connections;
  return (
    <div className="page">
      <h1>{t('settings.title')}</h1>
      <nav className="link-list" aria-label={t('settings.accountLinks')}>
        <Link to="/connect">
          <span>OpenAI</span> <StatusBadge status={openai.status} />
        </Link>
        <Link to="/connect">
          <span>Garmin</span> <StatusBadge status={garmin.status} />
        </Link>
        <Link to="/profile">{t('dashboard.links.profile')}</Link>
      </nav>
      <section className="card">
        <SettingsForm user={me.data.user} />
      </section>
      <ResetSection />
    </div>
  );
}
