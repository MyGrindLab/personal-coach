import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useActiveGoal, usePlanSessions } from '../api/hooks';
import type { Goal, PlanSessionItem } from '../api/types';
import { EmptyState, QueryView } from '../components/AsyncState';
import { Card } from '../components/Card';
import { addDays, formatDuration, startOfWeek, toIsoDate, today } from '../lib/dates';
import { useFormatters } from '../lib/format';
import { SessionView } from './plan/SessionView';

function GoalCard({ goal }: { goal: Goal }) {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const { target, assessment } = goal;
  const targetParts = [
    target.distance_km ? t('units.km', { value: fmt.number(target.distance_km, 1) }) : null,
    target.target_time_s ? formatDuration(target.target_time_s) : null,
    target.metric ?? null,
  ].filter(Boolean);
  return (
    <Card title={t('plan.goal')}>
      <p>
        <strong>{goal.description}</strong>
      </p>
      {targetParts.length > 0 && <p className="muted">{targetParts.join(' · ')}</p>}
      {target.event_date && (
        <p className="muted">{t('plan.eventDate', { date: fmt.longDate(target.event_date) })}</p>
      )}
      {assessment && !assessment.realistic && (
        <p className="warning-text">{t('plan.notRealistic', { reason: assessment.reason })}</p>
      )}
    </Card>
  );
}

function WeekDays({ start, items }: { start: Date; items: PlanSessionItem[] }) {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const days = Array.from({ length: 7 }, (_, i) => toIsoDate(addDays(start, i)));
  const todayIso = toIsoDate(today());
  return (
    <ol className="week">
      {days.map((day) => {
        const sessions = items.filter((item) => item.date === day);
        return (
          <li key={day} className={`week__day${day === todayIso ? ' week__day--today' : ''}`}>
            <h2 className="week__date">{fmt.weekdayDate(day)}</h2>
            {sessions.length === 0 ? (
              <p className="muted">{t('plan.restDay')}</p>
            ) : (
              sessions.map((item) => <SessionView key={item.id} item={item} />)
            )}
          </li>
        );
      })}
    </ol>
  );
}

export function PlanPage() {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const [offset, setOffset] = useState(0);
  const start = addDays(startOfWeek(today()), offset * 7);
  const end = addDays(start, 6);
  const from = toIsoDate(start);
  const to = toIsoDate(end);
  const goal = useActiveGoal();
  const sessions = usePlanSessions(from, to);

  return (
    <div className="page">
      <h1>{t('plan.title')}</h1>
      <QueryView query={goal}>{(g) => (g ? <GoalCard goal={g} /> : null)}</QueryView>

      <div className="week-nav">
        <button
          type="button"
          className="button button--secondary"
          aria-label={t('plan.prevWeek')}
          onClick={() => setOffset((o) => o - 1)}
        >
          ‹
        </button>
        <div className="week-nav__label">
          <strong>{t('plan.weekOf', { from: fmt.shortDate(from), to: fmt.shortDate(to) })}</strong>
          {offset !== 0 && (
            <button type="button" className="link-button" onClick={() => setOffset(0)}>
              {t('plan.thisWeek')}
            </button>
          )}
        </div>
        <button
          type="button"
          className="button button--secondary"
          aria-label={t('plan.nextWeek')}
          onClick={() => setOffset((o) => o + 1)}
        >
          ›
        </button>
      </div>

      <QueryView query={sessions}>
        {(items) =>
          items.length === 0 ? (
            <EmptyState>{goal.data ? t('plan.emptyWeek') : t('plan.noPlan')}</EmptyState>
          ) : (
            <WeekDays start={start} items={items} />
          )
        }
      </QueryView>
    </div>
  );
}
