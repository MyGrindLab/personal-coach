import { useEffect, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { isApiError } from './api/client';
import { useMe } from './api/hooks';
import { ErrorState, Loading } from './components/AsyncState';
import { OpenFromBot } from './pages/OpenFromBot';
import { isInTelegram } from './telegram';

const GATE_CODES = ['unauthorized', 'not_allowed', 'start_bot_first'] as const;
type GateCode = (typeof GATE_CODES)[number];

function gateCode(error: unknown): GateCode | null {
  if (!isApiError(error)) return null;
  return (GATE_CODES as readonly string[]).includes(error.code) ? (error.code as GateCode) : null;
}

function AuthenticatedGate({ children }: { children: ReactNode }) {
  const me = useMe();
  const { i18n } = useTranslation();
  const language = me.data?.user.language;

  // The language saved on the server wins over Telegram's client language.
  useEffect(() => {
    if (language && i18n.language !== language) void i18n.changeLanguage(language);
  }, [language, i18n]);

  if (me.isPending) return <Loading />;
  if (me.error) {
    const code = gateCode(me.error);
    if (code) return <OpenFromBot reason={code} />;
    return (
      <main className="gate">
        <ErrorState error={me.error} onRetry={() => void me.refetch()} />
      </main>
    );
  }
  return <>{children}</>;
}

/** Everything behind this gate can assume a valid Telegram session and a loaded /me. */
export function SessionGate({ children }: { children: ReactNode }) {
  if (!isInTelegram()) return <OpenFromBot />;
  return <AuthenticatedGate>{children}</AuthenticatedGate>;
}
