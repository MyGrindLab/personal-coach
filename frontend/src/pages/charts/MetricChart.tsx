import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { useTranslation } from 'react-i18next';
import { Card } from '../../components/Card';
import { EmptyState } from '../../components/AsyncState';

export interface Series<K extends string> {
  key: K;
  name: string;
  color: string;
}

type Row<K extends string> = { label: string } & Partial<Record<K, number | null>>;

const CHART_HEIGHT = 180;

function hasAnyValue<K extends string>(rows: Row<K>[], series: Series<K>[]): boolean {
  return rows.some((row) => series.some((s) => typeof row[s.key] === 'number'));
}

/**
 * A titled line or bar chart. Null values are gaps, not zeros.
 * A series with no numbers at all renders the empty state instead of a blank chart.
 */
export function MetricChart<K extends string>({
  title,
  rows,
  series,
  kind = 'line',
}: {
  title: string;
  rows: Row<K>[];
  series: Series<K>[];
  kind?: 'line' | 'bar';
}) {
  const { t } = useTranslation();
  const axisStyle = { fontSize: 11, fill: 'var(--hint-color)' };

  return (
    <Card title={title}>
      {!hasAnyValue(rows, series) ? (
        <EmptyState>{t('charts.noData')}</EmptyState>
      ) : (
        <div className="chart" role="img" aria-label={title}>
          <ResponsiveContainer width="100%" height={CHART_HEIGHT}>
            {kind === 'line' ? (
              <LineChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} opacity={0.3} />
                <XAxis dataKey="label" tick={axisStyle} minTickGap={16} />
                <YAxis tick={axisStyle} domain={['auto', 'auto']} width={48} />
                <Tooltip />
                {series.map((s) => (
                  <Line
                    key={s.key}
                    type="monotone"
                    dataKey={s.key}
                    name={s.name}
                    stroke={s.color}
                    strokeWidth={2}
                    dot={false}
                    connectNulls={false}
                    isAnimationActive={false}
                  />
                ))}
              </LineChart>
            ) : (
              <BarChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} opacity={0.3} />
                <XAxis dataKey="label" tick={axisStyle} minTickGap={8} />
                <YAxis tick={axisStyle} width={48} />
                <Tooltip />
                {series.map((s) => (
                  <Bar
                    key={s.key}
                    dataKey={s.key}
                    name={s.name}
                    fill={s.color}
                    isAnimationActive={false}
                  />
                ))}
              </BarChart>
            )}
          </ResponsiveContainer>
        </div>
      )}
    </Card>
  );
}
