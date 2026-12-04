import type { UseMutationResult } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { useDeleteAllData, useStartOver } from '../../api/hooks';
import type { ResetScope } from '../../api/types';
import { errorText } from '../../i18n/errors';
import { hapticNotify } from '../../telegram';

// Literal keys (not `settings.reset.${x}`) so the i18n catalog test sees every one of them.
const TEXT: Record<
  ResetScope,
  { body: string; button: string; confirm: string; yes: string; pending: string }
> = {
  start_over: {
    body: 'settings.reset.startOver.body',
    button: 'settings.reset.startOver.button',
    confirm: 'settings.reset.startOver.confirm',
    yes: 'settings.reset.startOver.yes',
    pending: 'settings.reset.startOver.pending',
  },
  delete_all: {
    body: 'settings.reset.deleteAll.body',
    button: 'settings.reset.deleteAll.button',
    confirm: 'settings.reset.deleteAll.confirm',
    yes: 'settings.reset.deleteAll.yes',
    pending: 'settings.reset.deleteAll.pending',
  },
};

/**
 * One destructive action: a description, a button, then an inline "are you sure?" step
 * (no window.confirm in the Telegram webview). Cancel gets focus, so Enter doesn't destroy data.
 */
function ResetAction({
  scope,
  mutation,
  asking,
  onAsk,
  onCancel,
  onConfirm,
  busy,
}: {
  scope: ResetScope;
  mutation: Pick<UseMutationResult<unknown, Error, void>, 'isPending' | 'error'>;
  asking: boolean;
  onAsk: () => void;
  onCancel: () => void;
  onConfirm: () => void;
  busy: boolean;
}) {
  const { t } = useTranslation();
  const text = TEXT[scope];
  const danger = scope === 'delete_all';
  const cancelRef = useRef<HTMLButtonElement>(null);
  const confirmId = `reset-${scope}-confirm`;

  useEffect(() => {
    if (asking) cancelRef.current?.focus();
  }, [asking]);

  return (
    <div className="reset-action">
      <p className="muted">{t(text.body)}</p>
      {asking ? (
        <div
          className={`confirm confirm--box${danger ? ' confirm--danger' : ''}`}
          role="group"
          aria-labelledby={confirmId}
        >
          <span id={confirmId}>{t(text.confirm)}</span>
          <div className="confirm__buttons">
            <button
              type="button"
              className={danger ? 'button button--danger' : 'button'}
              disabled={busy}
              onClick={onConfirm}
            >
              {t(mutation.isPending ? text.pending : text.yes)}
            </button>
            <button
              ref={cancelRef}
              type="button"
              className="button button--secondary"
              disabled={busy}
              onClick={onCancel}
            >
              {t('common.cancel')}
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          className={`button ${danger ? 'button--danger' : 'button--secondary'}`}
          disabled={busy}
          onClick={onAsk}
        >
          {t(text.button)}
        </button>
      )}
      <div aria-live="polite">
        {mutation.error && <p className="field__error">{errorText(t, mutation.error)}</p>}
      </div>
    </div>
  );
}

/** "Start over" section at the bottom of Settings: start over, or delete everything. */
export function ResetSection() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const startOver = useStartOver();
  const deleteAll = useDeleteAllData();
  const [asking, setAsking] = useState<ResetScope | null>(null);
  const busy = startOver.isPending || deleteAll.isPending;

  const ask = (scope: ResetScope) => {
    startOver.reset();
    deleteAll.reset();
    setAsking(scope);
  };

  const confirmStartOver = () =>
    startOver.mutate(undefined, {
      onSuccess: () => {
        hapticNotify('success');
        navigate('/');
      },
      onError: () => hapticNotify('error'),
      onSettled: () => setAsking(null),
    });

  // On success SessionGate replaces the whole app with "start the bot first".
  const confirmDeleteAll = () =>
    deleteAll.mutate(undefined, {
      onSuccess: () => hapticNotify('success'),
      onError: () => {
        hapticNotify('error');
        setAsking(null);
      },
    });

  return (
    <section className="card" aria-labelledby="reset-title">
      <h2 id="reset-title" className="card__title">
        {t('settings.reset.title')}
      </h2>
      <ResetAction
        scope="start_over"
        mutation={startOver}
        asking={asking === 'start_over'}
        onAsk={() => ask('start_over')}
        onCancel={() => setAsking(null)}
        onConfirm={confirmStartOver}
        busy={busy}
      />
      <ResetAction
        scope="delete_all"
        mutation={deleteAll}
        asking={asking === 'delete_all'}
        onAsk={() => ask('delete_all')}
        onCancel={() => setAsking(null)}
        onConfirm={confirmDeleteAll}
        busy={busy}
      />
    </section>
  );
}
