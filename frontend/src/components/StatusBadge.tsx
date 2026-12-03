import { useTranslation } from 'react-i18next';
import type { GarminStatus } from '../api/types';

const TONE: Record<GarminStatus, string> = {
  missing: 'neutral',
  valid: 'ok',
  invalid: 'bad',
  expired: 'bad',
};

export function StatusBadge({ status }: { status: GarminStatus }) {
  const { t } = useTranslation();
  return <span className={`badge badge--${TONE[status]}`}>{t(`status.${status}`)}</span>;
}
