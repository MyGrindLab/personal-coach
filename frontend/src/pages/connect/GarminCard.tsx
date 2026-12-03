import { useMemo, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { useDeleteGarminKey, useJob, usePutGarminKey, useSyncNow } from '../../api/hooks';
import type { GarminConnection, JobId } from '../../api/types';
import { Card } from '../../components/Card';
import { ExternalLink } from '../../components/ExternalLink';
import { Field } from '../../components/Field';
import { StatusBadge } from '../../components/StatusBadge';
import { errorText } from '../../i18n/errors';
import { toIsoDate } from '../../lib/dates';
import { useFormatters } from '../../lib/format';
import {
  computeKeyExpiry,
  GARMIN_VALIDITY_DAYS,
  validateGarminForm,
  type GarminFormError,
} from '../../lib/keys';
import { hapticNotify } from '../../telegram';
import { DeleteKeyButton } from './DeleteKeyButton';
import { Guide } from './Guide';
import { GARMIN_TOKEN_URL } from './links';

const FORM_ERROR_KEY: Record<GarminFormError, string> = {
  key_required: 'connect.garmin.errorRequired',
  key_too_short: 'connect.garmin.errorTooShort',
  date_invalid: 'connect.garmin.errorDateInvalid',
  date_in_future: 'connect.garmin.errorDateFuture',
  already_expired: 'connect.garmin.errorExpired',
};

function SyncControls({ connection }: { connection: GarminConnection }) {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const sync = useSyncNow();
  const [jobId, setJobId] = useState<JobId | null>(null);
  const job = useJob(jobId);
  const status = job.data?.status;
  const running = sync.isPending || status === 'queued' || status === 'running';

  return (
    <div className="sync">
      <p className="muted">
        {connection.last_sync_at
          ? t('connect.garmin.lastSync', { time: fmt.dateTime(connection.last_sync_at) })
          : t('connect.garmin.neverSynced')}
      </p>
      {connection.last_error && (
        <p className="field__error">
          {t('connect.garmin.lastError', { error: connection.last_error })}
        </p>
      )}
      <button
        type="button"
        className="button button--secondary"
        disabled={running}
        onClick={() => sync.mutate(undefined, { onSuccess: (res) => setJobId(res.job_id) })}
      >
        {running ? t('connect.garmin.syncing') : t('connect.garmin.sync')}
      </button>
      <div aria-live="polite">
        {sync.error && <p className="field__error">{errorText(t, sync.error)}</p>}
        {job.error && <p className="field__error">{errorText(t, job.error)}</p>}
        {status === 'done' && <p className="success">{t('connect.garmin.syncDone')}</p>}
        {status === 'failed' && (
          <p className="field__error">
            {t('connect.garmin.syncFailed', { error: job.data?.last_error ?? '' })}
          </p>
        )}
      </div>
    </div>
  );
}

export function GarminCard({
  connection,
  now = new Date(),
}: {
  connection: GarminConnection;
  now?: Date;
}) {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const [apiKey, setApiKey] = useState('');
  const [createdOn, setCreatedOn] = useState(() => toIsoDate(now));
  const [validityDays, setValidityDays] = useState<number>(90);
  const [errors, setErrors] = useState<{ apiKey?: string; createdOn?: string }>({});
  const save = usePutGarminKey();
  const remove = useDeleteGarminKey();

  const expiry = useMemo(
    () => computeKeyExpiry(createdOn, validityDays),
    [createdOn, validityDays],
  );

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const found = validateGarminForm({ apiKey, createdOn, validityDays }, now);
    const next = {
      apiKey: found.apiKey && t(FORM_ERROR_KEY[found.apiKey]),
      createdOn: found.createdOn && t(FORM_ERROR_KEY[found.createdOn]),
    };
    setErrors(next);
    if (next.apiKey || next.createdOn || expiry === null) {
      hapticNotify('error');
      return;
    }
    save.mutate(
      { api_key: apiKey.trim(), key_expires_at: expiry },
      {
        onSuccess: () => {
          setApiKey('');
          hapticNotify('success');
        },
        onError: (error) => {
          hapticNotify('error');
          // 422 validation_error on key_expires_at: already expired in the user's time zone.
          if (isApiError(error) && error.fields?.key_expires_at) {
            setErrors({ createdOn: t('connect.garmin.errorExpired') });
            return;
          }
          setErrors({
            apiKey:
              isApiError(error) && error.code === 'invalid_key'
                ? t('connect.garmin.errorInvalid')
                : errorText(t, error),
          });
        },
      },
    );
  };

  const connected = connection.status === 'valid';

  return (
    <Card title={t('connect.garmin.title')} actions={<StatusBadge status={connection.status} />}>
      <p className="muted">{t('connect.garmin.why')}</p>
      {connection.last4 && (
        <div className="key-row">
          <span>
            {t('connect.keyEnding', { last4: connection.last4 })}
            {connection.key_expires_at && (
              <span className="muted">
                {' · '}
                {connection.days_left !== null && connection.days_left >= 0
                  ? t('connect.garmin.expiresIn', {
                      date: fmt.shortDate(connection.key_expires_at),
                      count: connection.days_left,
                    })
                  : t('connect.garmin.expiresOn', {
                      date: fmt.shortDate(connection.key_expires_at),
                    })}
              </span>
            )}
          </span>
          <DeleteKeyButton pending={remove.isPending} onConfirm={() => remove.mutate()} />
        </div>
      )}
      {remove.error && <p className="field__error">{errorText(t, remove.error)}</p>}
      {connected && <SyncControls connection={connection} />}

      <Guide
        title={t('connect.garmin.guideTitle')}
        open={!connected}
        steps={[
          <>
            {t('connect.garmin.step1')}{' '}
            <ExternalLink href={GARMIN_TOKEN_URL}>
              connect.garmin.com/app/settings/personalApiToken
            </ExternalLink>
          </>,
          t('connect.garmin.step2'),
          t('connect.garmin.step3'),
          t('connect.garmin.step4'),
        ]}
      />

      <form className="form" onSubmit={onSubmit} noValidate>
        <Field label={t('connect.garmin.keyLabel')} error={errors.apiKey}>
          {(props) => (
            <input
              {...props}
              type="password"
              autoComplete="off"
              spellCheck={false}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          )}
        </Field>
        <div className="form__row">
          <Field label={t('connect.garmin.createdLabel')} error={errors.createdOn}>
            {(props) => (
              <input
                {...props}
                type="date"
                max={toIsoDate(now)}
                value={createdOn}
                onChange={(e) => setCreatedOn(e.target.value)}
              />
            )}
          </Field>
          <Field label={t('connect.garmin.validityLabel')}>
            {(props) => (
              <select
                {...props}
                value={validityDays}
                onChange={(e) => setValidityDays(Number(e.target.value))}
              >
                {GARMIN_VALIDITY_DAYS.map((days) => (
                  <option key={days} value={days}>
                    {days === 365
                      ? t('connect.garmin.year')
                      : t('connect.garmin.days', { count: days })}
                  </option>
                ))}
              </select>
            )}
          </Field>
        </div>
        {expiry && (
          <p className="muted" data-testid="garmin-expiry">
            {t('connect.garmin.expiresOn', { date: fmt.longDate(expiry) })}
          </p>
        )}
        <button type="submit" className="button" disabled={save.isPending}>
          {save.isPending ? t('common.saving') : t('connect.garmin.save')}
        </button>
        {save.isSuccess && !save.isPending && (
          <p className="success" role="status">
            {t('connect.garmin.saved')}
          </p>
        )}
      </form>
    </Card>
  );
}
