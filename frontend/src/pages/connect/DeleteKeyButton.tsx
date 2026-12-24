import { useState } from 'react';
import { useTranslation } from 'react-i18next';

/** Two-step delete: first tap asks, second tap confirms. Avoids window.confirm in the webview. */
export function DeleteKeyButton({
  onConfirm,
  pending,
}: {
  onConfirm: () => void;
  pending: boolean;
}) {
  const { t } = useTranslation();
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return (
      <button type="button" className="button button--danger-text" onClick={() => setAsking(true)}>
        {t('common.delete')}
      </button>
    );
  }
  return (
    <div className="confirm" role="group" aria-label={t('connect.deleteConfirm')}>
      <span>{t('connect.deleteConfirm')}</span>
      <button
        type="button"
        className="button button--danger"
        disabled={pending}
        onClick={() => {
          onConfirm();
          setAsking(false);
        }}
      >
        {t('common.yes')}
      </button>
      <button type="button" className="button button--secondary" onClick={() => setAsking(false)}>
        {t('common.no')}
      </button>
    </div>
  );
}
