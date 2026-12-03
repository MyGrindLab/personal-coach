import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import type { Exercise, PlanSessionItem, Session } from '../../api/types';
import { formatPace } from '../../lib/dates';

function intensityParts(session: Session, t: TFunction): string[] {
  const parts = [t('plan.minutes', { count: session.duration_min })];
  const { hr_zone, rpe, pace_min_km } = session.intensity;
  if (hr_zone !== null) parts.push(t('plan.zone', { zone: hr_zone }));
  if (pace_min_km !== null) {
    parts.push(
      t('plan.pace', { from: formatPace(pace_min_km.from), to: formatPace(pace_min_km.to) }),
    );
  }
  if (rpe !== null) parts.push(t('plan.rpe', { rpe }));
  return parts;
}

function ExerciseLine({ exercise }: { exercise: Exercise }) {
  const { t } = useTranslation();
  const parts: string[] = [];
  if (exercise.sets !== null && exercise.reps !== null) {
    parts.push(t('plan.sets', { sets: exercise.sets, reps: exercise.reps }));
  } else if (exercise.sets !== null && exercise.duration_s !== null) {
    parts.push(t('plan.setsTime', { sets: exercise.sets, seconds: exercise.duration_s }));
  }
  if (exercise.rest_s !== null) parts.push(t('plan.rest', { seconds: exercise.rest_s }));
  if (exercise.load_hint) parts.push(exercise.load_hint);
  return (
    <li>
      <strong>{exercise.name}</strong>
      {parts.length > 0 && <span className="muted"> — {parts.join(', ')}</span>}
    </li>
  );
}

/** One planned session: headline always visible, blocks and "why" behind a disclosure. */
export function SessionView({ item }: { item: PlanSessionItem }) {
  const { t } = useTranslation();
  const { session } = item;
  const isRest = session.type === 'rest';
  return (
    <article className={`session session--${item.status}`}>
      <div className="session__head">
        <div>
          <h3 className="session__title">{session.title}</h3>
          <p className="session__meta">
            {t(`plan.type.${session.type}`)}
            {!isRest && ` · ${intensityParts(session, t).join(' · ')}`}
          </p>
        </div>
        <span className={`badge badge--${item.status === 'done' ? 'ok' : 'neutral'}`}>
          {t(`plan.status.${item.status}`)}
        </span>
      </div>
      {(session.blocks.length > 0 || session.why) && (
        <details className="session__details">
          <summary>{t('plan.details')}</summary>
          {session.blocks.map((block, index) => (
            <div key={index} className="session__block">
              <h4>
                {t(`plan.block.${block.kind}`)}
                {block.repeats !== null && ` ${t('plan.repeats', { count: block.repeats })}`}
              </h4>
              <p>{block.description}</p>
              {block.exercises.length > 0 && (
                <ul>
                  {block.exercises.map((exercise) => (
                    <ExerciseLine key={exercise.exercise_key} exercise={exercise} />
                  ))}
                </ul>
              )}
            </div>
          ))}
          {session.why && (
            <p className="session__why">
              <strong>{t('plan.why')}:</strong> {session.why}
            </p>
          )}
        </details>
      )}
    </article>
  );
}
