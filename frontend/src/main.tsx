import { QueryClient } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { isApiError } from './api/client';
import { initI18n, pickLanguage } from './i18n';
import { getTelegramLanguage, initTelegram, overrideInitData } from './telegram';
import './styles.css';

async function enableMocks(): Promise<void> {
  if (import.meta.env.VITE_USE_MOCKS !== 'true') return;
  // Dev only: run on msw mocks of /api/v1 with a fake session, no backend or Telegram needed.
  const { worker } = await import('./mocks/browser');
  overrideInitData('mock-init-data');
  await worker.start({ onUnhandledRequest: 'bypass' });
}

async function bootstrap(): Promise<void> {
  initTelegram();
  initI18n(pickLanguage(getTelegramLanguage() ?? navigator.language));
  await enableMocks();

  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        // 4xx answers won't change on retry; network errors and 5xx get one more try.
        retry: (failures, error) =>
          failures < 1 && !(isApiError(error) && error.status >= 400 && error.status < 500),
      },
    },
  });

  const root = document.getElementById('root');
  if (!root) throw new Error('#root is missing in index.html');
  createRoot(root).render(
    <StrictMode>
      <App queryClient={queryClient} />
    </StrictMode>,
  );
}

void bootstrap();
