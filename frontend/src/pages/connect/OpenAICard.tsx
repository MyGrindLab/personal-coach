import { useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { useDeleteOpenAIKey, usePutOpenAIKey } from '../../api/hooks';
import type { OpenAIConnection } from '../../api/types';
import { Card } from '../../components/Card';
import { ExternalLink } from '../../components/ExternalLink';
import { Field } from '../../components/Field';
import { StatusBadge } from '../../components/StatusBadge';
import { errorText } from '../../i18n/errors';
import { validateOpenAIKey, type OpenAIFormError } from '../../lib/keys';
import { hapticNotify } from '../../telegram';
import { DeleteKeyButton } from './DeleteKeyButton';
import { Guide } from './Guide';
import { OPENAI_BILLING_URL, OPENAI_KEYS_URL } from './links';

const FORM_ERROR_KEY: Record<OpenAIFormError, string> = {
  key_required: 'connect.openai.errorRequired',
  key_format: 'connect.openai.errorFormat',
};

export function OpenAICard({ connection }: { connection: OpenAIConnection }) {
  const { t } = useTranslation();
  const [apiKey, setApiKey] = useState('');
  const [model, setModel] = useState('');
  const [keyError, setKeyError] = useState<string | null>(null);
  const [modelError, setModelError] = useState<string | null>(null);
  const save = usePutOpenAIKey();
  const remove = useDeleteOpenAIKey();

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const formError = validateOpenAIKey(apiKey);
    if (formError) {
      setKeyError(t(FORM_ERROR_KEY[formError]));
      hapticNotify('error');
      return;
    }
    setKeyError(null);
    setModelError(null);
    const trimmedModel = model.trim();
    save.mutate(
      { api_key: apiKey.trim(), ...(trimmedModel ? { model: trimmedModel } : {}) },
      {
        onSuccess: () => {
          setApiKey('');
          hapticNotify('success');
        },
        onError: (error) => {
          hapticNotify('error');
          // 422 validation_error on `model`: the server has no default (OPENAI_MODEL unset).
          if (isApiError(error) && error.fields?.model) {
            setModelError(t('connect.openai.errorModelRequired'));
            return;
          }
          setKeyError(
            isApiError(error) && error.code === 'invalid_key'
              ? t('connect.openai.errorInvalid')
              : errorText(t, error),
          );
        },
      },
    );
  };

  const connected = connection.status === 'valid';

  return (
    <Card title={t('connect.openai.title')} actions={<StatusBadge status={connection.status} />}>
      <p className="muted">{t('connect.openai.why')}</p>
      {connection.last4 && (
        <div className="key-row">
          <span>
            {t('connect.keyEnding', { last4: connection.last4 })}
            {connection.model && <span className="muted"> · {connection.model}</span>}
          </span>
          <DeleteKeyButton pending={remove.isPending} onConfirm={() => remove.mutate()} />
        </div>
      )}
      {remove.error && <p className="field__error">{errorText(t, remove.error)}</p>}

      <Guide
        title={t('connect.openai.guideTitle')}
        open={!connected}
        steps={[
          <>
            {t('connect.openai.step1')}{' '}
            <ExternalLink href={OPENAI_KEYS_URL}>platform.openai.com/api-keys</ExternalLink>
          </>,
          t('connect.openai.step2'),
          t('connect.openai.step3'),
          <>
            {t('connect.openai.step4')}{' '}
            <ExternalLink href={OPENAI_BILLING_URL}>{t('connect.openai.billingLink')}</ExternalLink>
          </>,
          t('connect.openai.step5'),
        ]}
      />

      <form className="form" onSubmit={onSubmit} noValidate>
        <Field label={t('connect.openai.keyLabel')} error={keyError}>
          {(props) => (
            <input
              {...props}
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder={t('connect.openai.keyPlaceholder')}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          )}
        </Field>
        <Field
          label={t('connect.openai.modelLabel')}
          hint={t('connect.openai.modelHint')}
          error={modelError}
        >
          {(props) => (
            <input
              {...props}
              type="text"
              autoComplete="off"
              spellCheck={false}
              maxLength={64}
              value={model}
              onChange={(e) => setModel(e.target.value)}
            />
          )}
        </Field>
        <button type="submit" className="button" disabled={save.isPending}>
          {save.isPending ? t('common.saving') : t('connect.openai.save')}
        </button>
        {save.isSuccess && !save.isPending && (
          <p className="success" role="status">
            {t('connect.openai.saved')}
          </p>
        )}
      </form>
    </Card>
  );
}
