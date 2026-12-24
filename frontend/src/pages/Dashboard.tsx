import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { useActivities, useMe, usePlanSessions, useReadiness } from '../api/hooks';
import type { Me, OnboardingState, Readiness } from '../api/types';
import { Banner } from '../components/Banner';
import { Card } from '../components/Card';
import { EmptyState, QueryView } from '../components/AsyncState';
import { formatDuration, toIsoDate, today } from '../lib/dates';
import { useFormatters } from '../lib/format';
import { canCloseApp, closeApp } from '../telegram';
import { SessionView } from './plan/SessionView';

const EXPIRY_WARN_DAYS = 7;

/** Chat-first onboarding: `new` needs an OpenAI key, `chatting` needs a plan from the chat. */
function OnboardingBanner({ state }: { state: OnboardingState }) {
  const { t } = useTranslation();
  if (state === 'new') {
    return (
      <Banner tone="info" action={{ to: '/connect', label: t('dashboard.onboarding.connect') }}>
        {t('dashboard.onboarding.new')}
      </Banner>
    );
  }
  if (state === 'chatting') {
    const action = canCloseApp()
      ? { onClick: closeApp, label: t('dashboard.onboarding.toChat') }
      : undefined;
    return (
      <Banner tone="info" action={action}>
        {t('dashboard.onboarding.chatting')}
      </Banner>
    );
  }
  return null;
}

function ConnectionBanners({ me }: { me: Me }) {
  const { t } = useTranslation();
  const { openai, garmin } = me.connections;
  const fix = { to: '/connect', label: t('dashboard.banner.fix') };
  const banners: { key: string; text: string; tone: 'warning' | 'info' }[] = [];

  // While onboarding is `new` the onboarding banner already asks for the OpenAI key.
  if (me.user.onboarding_state !== 'new') {
    if (openai.status === 'missing') {
      banners.push({ key: 'openai', text: t('dashboard.banner.openaiMissing'), tone: 'warning' });
    } else if (openai.status === 'invalid') {
      banners.push({ key: 'openai', text: t('dashboard.banner.openaiInvalid'), tone: 'warning' });
    }
  }

  if (garmin.status === 'missing') {
    banners.push({ key: 'garmin', text: t('dashboard.banner.garminMissing'), tone: 'info' });
  } else if (garmin.status === 'invalid') {
    banners.push({ key: 'garmin', text: t('dashboard.banner.garminInvalid'), tone: 'warning' });
  } else if (garmin.status === 'expired') {
    banners.push({ key: 'garmin', text: t('dashboard.banner.garminExpired'), tone: 'warning' });
  } else if (garmin.days_left !== null && garmin.days_left <= EXPIRY_WARN_DAYS) {
    const text =
      garmin.days_left <= 0
        ? t('dashboard.banner.garminExpiresToday')
        : t('dashboard.banner.garminExpiring', { count: garmin.days_left });
    banners.push({ key: 'garmin', text, tone: 'warning' });
  }

  return (
    <>
      {banners.map((b) => (
        <Banner key={b.key} tone={b.tone} action={fix}>
          {b.text}
        </Banner>
      ))}
    </>
  );
}

function ReadinessBody({ readiness }: { readiness: Readiness }) {
  const { t } = useTranslation();
  if (readiness.score === null && readiness.factors.length === 0) {
    return <EmptyState>{t('dashboard.readiness.noData')}</EmptyState>;
  }
  return (
    <div className={`readiness readiness--${readiness.label}`}>
      <div className="readiness__score">
        {readiness.score !== null && <span className="readiness__number">{readiness.score}</span>}
        <span className="readiness__label">
          {t(`dashboard.readiness.label.${readiness.label}`)}
        </span>
      </div>
      {readiness.factors.length > 0 && (
        <>
          <h3 className="subheading">{t('dashboard.readiness.factors')}</h3>
          <ul className="factors">
            {readiness.factors.map((f) => (
              <li key={f.name}>
                <span>{t(`readiness.factor.${f.name}`, { defaultValue: f.name })}</span>
                <span>
                  {f.value ?? t('common.notSet')}
                  {f.baseline !== null && (
                    <span className="muted">
                      {' '}
                      ({t('dashboard.readiness.baseline', { value: f.baseline })})
                    </span>
                  )}
                  <span className={`factor__effect factor__effect--${f.effect}`}>
                    {' '}
                    {t(`readiness.effect.${f.effect}`)}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function TodaySession({ hasPlan }: { hasPlan: boolean }) {
  const { t } = useTranslation();
  const date = toIsoDate(today());
  const sessions = usePlanSessions(date, date);
  return (
    <Card title={t('dashboard.today.title')}>
      <QueryView query={sessions}>
        {(items) =>
          items.length === 0 ? (
            <EmptyState>
              {t(hasPlan ? 'dashboard.today.none' : 'dashboard.today.noPlan')}
            </EmptyState>
          ) : (
            items.map((item) => <SessionView key={item.id} item={item} />)
          )
        }
      </QueryView>
    </Card>
  );
}

function RecentActivities() {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const activities = useActivities(5);
  return (
    <Card title={t('dashboard.activities.title')}>
      <QueryView query={activities}>
        {(items) =>
          items.length === 0 ? (
            <EmptyState>{t('dashboard.activities.empty')}</EmptyState>
          ) : (
            <ul className="list">
              {items.map((a) => (
                <li key={a.id} className="list__row">
                  <span>
                    <strong>{a.sport}</strong>{' '}
                    <span className="muted">{fmt.dateTime(a.start_time)}</span>
                  </span>
                  <span className="muted">
                    {[
                      a.duration_s !== null ? formatDuration(a.duration_s) : null,
                      a.distance_m !== null
                        ? t('units.km', { value: fmt.number(a.distance_m / 1000, 1) })
                        : null,
                      a.avg_hr !== null ? t('units.bpm', { value: a.avg_hr }) : null,
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                </li>
              ))}
            </ul>
          )
        }
      </QueryView>
    </Card>
  );
}

export function DashboardPage() {
  const { t } = useTranslation();
  const me = useMe();
  const readiness = useReadiness();
  // SessionGate guarantees /me is loaded.
  if (!me.data) return null;
  const { user } = me.data;

  return (
    <div className="page">
      <h1>{t('dashboard.greeting', { name: user.first_name })}</h1>

      {user.training_hold && (
        <Banner tone="danger" title={t('dashboard.hold.title')}>
          {t('dashboard.hold.body')}
        </Banner>
      )}
      <OnboardingBanner state={user.onboarding_state} />
      <ConnectionBanners me={me.data} />

      <Card title={t('dashboard.readiness.title')}>
        <QueryView query={readiness}>{(r) => <ReadinessBody readiness={r} />}</QueryView>
      </Card>

      {!user.training_hold && <TodaySession hasPlan={user.onboarding_state === 'active'} />}
      <RecentActivities />

      <nav className="link-list" aria-label={t('settings.accountLinks')}>
        <Link to="/connect">{t('dashboard.links.connect')}</Link>
        <Link to="/profile">{t('dashboard.links.profile')}</Link>
        <Link to="/upload">{t('dashboard.links.upload')}</Link>
      </nav>
    </div>
  );
}
