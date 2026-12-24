import { useTranslation } from 'react-i18next';
import { useConstraints, useToggleConstraint } from '../../api/hooks';
import type { HealthConstraint } from '../../api/types';
import { EmptyState, QueryView } from '../../components/AsyncState';
import { Card } from '../../components/Card';
import { errorText } from '../../i18n/errors';

function ConstraintRow({ constraint }: { constraint: HealthConstraint }) {
  const { t } = useTranslation();
  const toggle = useToggleConstraint();
  return (
    <li className="constraint">
      <div>
        <p className={constraint.active ? '' : 'muted'}>{constraint.description}</p>
        <p className="muted small">{t(`profile.source.${constraint.source}`)}</p>
        {toggle.error && <p className="field__error">{errorText(t, toggle.error)}</p>}
      </div>
      <label className="switch">
        <input
          type="checkbox"
          role="switch"
          checked={constraint.active}
          disabled={toggle.isPending}
          aria-label={`${t('profile.constraintActive')}: ${constraint.description}`}
          onChange={(e) => toggle.mutate({ id: constraint.id, active: e.target.checked })}
        />
        <span aria-hidden="true">{t('profile.constraintActive')}</span>
      </label>
    </li>
  );
}

export function ConstraintsCard() {
  const { t } = useTranslation();
  const constraints = useConstraints();
  return (
    <Card title={t('profile.constraints')}>
      <p className="muted">{t('profile.constraintsIntro')}</p>
      <QueryView query={constraints}>
        {(items) =>
          items.length === 0 ? (
            <EmptyState>{t('profile.constraintsEmpty')}</EmptyState>
          ) : (
            <ul className="plain-list">
              {items.map((c) => (
                <ConstraintRow key={c.id} constraint={c} />
              ))}
            </ul>
          )
        }
      </QueryView>
    </Card>
  );
}
