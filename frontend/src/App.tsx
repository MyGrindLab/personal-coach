import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { lazy, Suspense } from 'react';
import { HashRouter, Navigate, Route, Routes } from 'react-router-dom';
import { Loading } from './components/AsyncState';
import { Layout } from './components/Layout';
import { ConnectPage } from './pages/connect/ConnectPage';
import { DashboardPage } from './pages/Dashboard';
import { PlanPage } from './pages/Plan';
import { ProfilePage } from './pages/profile/ProfilePage';
import { SettingsPage } from './pages/Settings';
import { UploadPage } from './pages/Upload';
import { SessionGate } from './SessionGate';

// recharts is most of the bundle: load it only when Charts is opened.
const ChartsPage = lazy(() => import('./pages/Charts').then((m) => ({ default: m.ChartsPage })));

/** Opt into React Router v7 behavior now (also silences its upgrade warnings). */
export const ROUTER_FUTURE = { v7_startTransition: true, v7_relativeSplatPath: true } as const;

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<DashboardPage />} />
      <Route path="/connect" element={<ConnectPage />} />
      <Route path="/settings" element={<SettingsPage />} />
      <Route
        path="/charts"
        element={
          <Suspense fallback={<Loading />}>
            <ChartsPage />
          </Suspense>
        }
      />
      <Route path="/plan" element={<PlanPage />} />
      <Route path="/upload" element={<UploadPage />} />
      <Route path="/profile" element={<ProfilePage />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export function App({ queryClient }: { queryClient: QueryClient }) {
  return (
    <QueryClientProvider client={queryClient}>
      {/* HashRouter: Telegram passes launch data in the URL, the hash keeps routes out of its way. */}
      <HashRouter future={ROUTER_FUTURE}>
        <SessionGate>
          <Layout>
            <AppRoutes />
          </Layout>
        </SessionGate>
      </HashRouter>
    </QueryClientProvider>
  );
}
