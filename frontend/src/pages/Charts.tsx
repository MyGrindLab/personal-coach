import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useDailyMetrics, useWeeklyLoad } from '../api/hooks';
import type { DailyMetric, WeeklyLoad } from '../api/types';
import { EmptyState, QueryView } from '../components/AsyncState';
import { addDays, toIsoDate, today } from '../lib/dates';
import { useFormatters } from '../lib/format';
import { getThemeParams } from '../telegram';
import { MetricChart } from './charts/MetricChart';

const RANGES = [30, 90] as const;
type Range = (typeof RANGES)[number];

function useChartColors() {
  const theme = getThemeParams();
  return {
    primary: theme.button_color ?? '#2481cc',
    secondary: theme.hint_color ?? '#999999',
  };
}

function DailyCharts({ rows }: { rows: DailyMetric[] }) {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const colors = useChartColors();
  const data = useMemo(
    () => rows.map((row) => ({ ...row, label: fmt.shortDate(row.date) })),
    [rows, fmt],
  );
  return (
    <>
      <MetricChart
        title={t('charts.sleep')}
        rows={data}
        series={[{ key: 'sleep_h', name: t('charts.sleep'), color: colors.primary }]}
      />
      <MetricChart
        title={t('charts.hrv')}
        rows={data}
        series={[{ key: 'hrv_avg', name: 'HRV', color: colors.primary }]}
      />
      <MetricChart
        title={t('charts.bodyBattery')}
        rows={data}
        series={[
          { key: 'bb_max', name: t('charts.bbMax'), color: colors.primary },
          { key: 'bb_min', name: t('charts.bbMin'), color: colors.secondary },
        ]}
      />
      <MetricChart
        title={t('charts.restingHr')}
        rows={data}
        series={[{ key: 'resting_hr', name: t('charts.restingHr'), color: colors.primary }]}
      />
    </>
  );
}

function WeeklyCharts({ rows }: { rows: WeeklyLoad[] }) {
  const { t } = useTranslation();
  const fmt = useFormatters();
  const colors = useChartColors();
  const data = useMemo(
    () =>
      rows.map((row) => ({
        label: fmt.shortDate(row.week_start),
        hours: Math.round((row.duration_min / 60) * 10) / 10,
        training_load: row.training_load,
      })),
    [rows, fmt],
  );
  return (
    <>
      <MetricChart
        kind="bar"
        title={t('charts.weeklyTime')}
        rows={data}
        series={[{ key: 'hours', name: t('charts.weeklyTime'), color: colors.primary }]}
      />
      <MetricChart
        kind="bar"
        title={t('charts.weeklyLoad')}
        rows={data}
        series={[{ key: 'training_load', name: t('charts.weeklyLoad'), color: colors.primary }]}
      />
    </>
  );
}

export function ChartsPage() {
  const { t } = useTranslation();
  const [range, setRange] = useState<Range>(30);
  const to = today();
  const daily = useDailyMetrics(toIsoDate(addDays(to, -(range - 1))), toIsoDate(to));
  const weekly = useWeeklyLoad(12);

  return (
    <div className="page">
      <h1>{t('charts.title')}</h1>
      <div className="segmented" role="group" aria-label={t('charts.range')}>
        {RANGES.map((value) => (
          <button
            key={value}
            type="button"
            className="segmented__item"
            aria-pressed={range === value}
            onClick={() => setRange(value)}
          >
            {t('charts.days', { count: value })}
          </button>
        ))}
      </div>

      <QueryView query={daily}>
        {(rows) =>
          rows.length === 0 ? (
            <EmptyState>{t('charts.noDataAtAll')}</EmptyState>
          ) : (
            <DailyCharts rows={rows} />
          )
        }
      </QueryView>

      <QueryView query={weekly}>
        {(rows) => (rows.length === 0 ? null : <WeeklyCharts rows={rows} />)}
      </QueryView>
    </div>
  );
}
