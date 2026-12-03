import { useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { useProfile, useUpdateProfile } from '../../api/hooks';
import type { Profile, ProfileHealth } from '../../api/types';
import { QueryView } from '../../components/AsyncState';
import { Field } from '../../components/Field';
import { errorText } from '../../i18n/errors';
import { hapticNotify } from '../../telegram';
import { ConstraintsCard } from './ConstraintsCard';
import {
  HEALTH_TEXT_MAX,
  LABEL_MAX,
  NUMBER_RULES,
  toFormValues,
  toPatch,
  WEEKDAYS,
  type NumberField,
  type NumberIssues,
  type ProfileFormValues,
} from './profileForm';

type TextField = Exclude<keyof ProfileFormValues, 'days' | 'health'>;

const HEALTH_FIELDS: { key: keyof ProfileHealth; label: string }[] = [
  { key: 'injuries', label: 'profile.injuries' },
  { key: 'health_issues', label: 'profile.healthIssues' },
  { key: 'medications', label: 'profile.medications' },
  { key: 'preferences', label: 'profile.preferences' },
];

function ProfileForm({ profile }: { profile: Profile }) {
  const { t } = useTranslation();
  const [values, setValues] = useState(() => toFormValues(profile));
  const [invalid, setInvalid] = useState<NumberIssues>({});
  const save = useUpdateProfile();

  const setText = (key: TextField, value: string) => {
    save.reset();
    setValues((prev) => ({ ...prev, [key]: value }));
  };
  const setHealth = (key: keyof ProfileHealth, value: string) => {
    save.reset();
    setValues((prev) => ({ ...prev, health: { ...prev.health, [key]: value } }));
  };
  const toggleDay = (day: string) => {
    save.reset();
    setValues((prev) => ({
      ...prev,
      days: prev.days.includes(day) ? prev.days.filter((d) => d !== day) : [...prev.days, day],
    }));
  };

  const numberError = (field: NumberField) => {
    const issue = invalid[field];
    if (!issue) return null;
    if (issue === 'not_a_number') return t('profile.invalidNumber');
    const { min, max, integer } = NUMBER_RULES[field];
    return t(integer ? 'profile.wholeNumber' : 'profile.outOfRange', { min, max });
  };

  const numberInput = (field: NumberField, label: string) => (
    <Field label={t(label)} error={numberError(field)}>
      {(props) => (
        <input
          {...props}
          type="text"
          inputMode="decimal"
          value={values[field]}
          onChange={(e) => setText(field, e.target.value)}
        />
      )}
    </Field>
  );

  const textInput = (field: TextField, label: string, hint?: string, listField = false) => (
    <Field label={t(label)} hint={hint}>
      {(props) => (
        <input
          {...props}
          type="text"
          maxLength={listField ? undefined : LABEL_MAX}
          value={values[field]}
          onChange={(e) => setText(field, e.target.value)}
        />
      )}
    </Field>
  );

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const result = toPatch(values);
    if (!result.ok) {
      setInvalid(result.invalid);
      hapticNotify('error');
      return;
    }
    setInvalid({});
    save.mutate(result.patch, {
      onSuccess: (updated) => {
        hapticNotify('success');
        setValues(toFormValues(updated));
      },
      onError: () => hapticNotify('error'),
    });
  };

  return (
    <form className="form" onSubmit={onSubmit} noValidate>
      <section className="card">
        <h2 className="card__title">{t('profile.body')}</h2>
        <div className="form__row">
          {numberInput('age', 'profile.age')}
          <Field label={t('profile.sex')}>
            {(props) => (
              <select
                {...props}
                value={values.sex}
                onChange={(e) => setText('sex', e.target.value)}
              >
                <option value="">{t('profile.sexOptions.unset')}</option>
                <option value="male">{t('profile.sexOptions.male')}</option>
                <option value="female">{t('profile.sexOptions.female')}</option>
              </select>
            )}
          </Field>
        </div>
        <div className="form__row">
          {numberInput('height_cm', 'profile.height')}
          {numberInput('weight_kg', 'profile.weight')}
        </div>
      </section>

      <section className="card">
        <h2 className="card__title">{t('profile.training')}</h2>
        {textInput('sports', 'profile.sports', t('profile.listHint'), true)}
        {textInput('experience', 'profile.experience')}
        <div className="form__row">
          {numberInput('hours', 'profile.weeklyHours')}
          {numberInput('km', 'profile.weeklyKm')}
        </div>
        <fieldset className="days">
          <legend className="field__label">{t('profile.days')}</legend>
          {WEEKDAYS.map((day) => (
            <label key={day} className="chip">
              <input
                type="checkbox"
                checked={values.days.includes(day)}
                onChange={() => toggleDay(day)}
              />
              <span>{t(`profile.weekdays.${day}`)}</span>
            </label>
          ))}
        </fieldset>
        <div className="form__row">
          {numberInput('minutes', 'profile.minutes')}
          {textInput('preferred_time', 'profile.preferredTime')}
        </div>
        {textInput('equipment', 'profile.equipment', t('profile.listHint'), true)}
        {textInput('location', 'profile.location')}
      </section>

      <section className="card">
        <h2 className="card__title">{t('profile.health')}</h2>
        <p className="muted">{t('profile.healthNote')}</p>
        {HEALTH_FIELDS.map(({ key, label }) => (
          <Field key={key} label={t(label)}>
            {(props) => (
              <textarea
                {...props}
                rows={2}
                maxLength={HEALTH_TEXT_MAX}
                value={values.health[key]}
                onChange={(e) => setHealth(key, e.target.value)}
              />
            )}
          </Field>
        ))}
      </section>

      <button type="submit" className="button" disabled={save.isPending}>
        {save.isPending ? t('common.saving') : t('common.save')}
      </button>
      <div aria-live="polite">
        {save.isSuccess && <p className="success">{t('profile.saved')}</p>}
        {save.error && <p className="field__error">{errorText(t, save.error)}</p>}
      </div>
    </form>
  );
}

export function ProfilePage() {
  const { t } = useTranslation();
  const profile = useProfile();
  return (
    <div className="page">
      <h1>{t('profile.title')}</h1>
      <QueryView query={profile}>{(p) => <ProfileForm profile={p} />}</QueryView>
      <ConstraintsCard />
    </div>
  );
}
