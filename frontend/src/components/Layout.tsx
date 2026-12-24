import { useEffect, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { NavLink, useLocation, useNavigate } from 'react-router-dom';
import { showBackButton } from '../telegram';

const TABS = [
  { to: '/', key: 'nav.home', end: true },
  { to: '/plan', key: 'nav.plan', end: false },
  { to: '/charts', key: 'nav.charts', end: false },
  { to: '/upload', key: 'nav.upload', end: false },
  { to: '/settings', key: 'nav.settings', end: false },
] as const;

const TAB_PATHS = new Set<string>(TABS.map((tab) => tab.to));

/** Pages that are not tabs (e.g. /connect) get Telegram's native Back button. */
function useTelegramBackButton() {
  const location = useLocation();
  const navigate = useNavigate();
  const isTab = TAB_PATHS.has(location.pathname);
  useEffect(() => {
    if (isTab) return;
    return showBackButton(() => navigate(-1));
  }, [isTab, navigate]);
}

export function Layout({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  useTelegramBackButton();
  return (
    <div className="layout">
      <main className="layout__main">{children}</main>
      <nav className="tabbar" aria-label={t('nav.label')}>
        {TABS.map((tab) => (
          <NavLink
            key={tab.to}
            to={tab.to}
            end={tab.end}
            className={({ isActive }) => `tabbar__item${isActive ? ' tabbar__item--active' : ''}`}
          >
            {t(tab.key)}
          </NavLink>
        ))}
      </nav>
    </div>
  );
}
