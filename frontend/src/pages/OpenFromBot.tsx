import { useTranslation } from 'react-i18next';

/** Shown when the page has no Telegram initData, or the API refuses the session. */
export function OpenFromBot({
  reason,
}: {
  reason?: 'unauthorized' | 'not_allowed' | 'start_bot_first';
}) {
  const { t } = useTranslation();
  if (reason) {
    const titleKey = {
      unauthorized: 'gate.unauthorizedTitle',
      not_allowed: 'gate.notAllowedTitle',
      start_bot_first: 'gate.startBotTitle',
    }[reason];
    return (
      <main className="gate">
        <h1>{t(titleKey)}</h1>
        <p>{t(`errors.${reason}`)}</p>
      </main>
    );
  }
  return (
    <main className="gate">
      <h1>{t('gate.outsideTitle')}</h1>
      <p>{t('gate.outsideBody')}</p>
      <ol>
        <li>{t('gate.outsideStep1')}</li>
        <li>{t('gate.outsideStep2')}</li>
      </ol>
    </main>
  );
}
