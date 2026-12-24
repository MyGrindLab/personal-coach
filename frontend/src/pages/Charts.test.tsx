import { screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { cloneElement, isValidElement, type ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { DailyMetric } from '../api/types';
import { server } from '../mocks/server';
import { renderWithProviders } from '../test/utils';
import { ChartsPage } from './Charts';

// jsdom has no layout, so ResponsiveContainer would measure 0×0 and draw nothing.
vi.mock('recharts', async (importOriginal) => {
  const mod = await importOriginal<typeof import('recharts')>();
  return {
    ...mod,
    ResponsiveContainer: ({ children }: { children: ReactNode }) =>
      isValidElement<{ width?: number; height?: number }>(children)
        ? cloneElement(children, { width: 400, height: 180 })
        : null,
  };
});

function day(date: string, overrides: Partial<DailyMetric>): DailyMetric {
  return {
    date,
    sleep_h: null,
    sleep_score: null,
    hrv_avg: null,
    hrv_status: null,
    bb_max: null,
    bb_min: null,
    resting_hr: null,
    stress_avg: null,
    steps: null,
    vo2max: null,
    weight_kg: null,
    ...overrides,
  };
}

describe('Charts', () => {
  it('draws series with null gaps and shows an empty state for all-null series', async () => {
    server.use(
      http.get('*/api/v1/metrics/daily', () =>
        HttpResponse.json([
          day('2026-01-01', { hrv_avg: 60, bb_max: 80, bb_min: 20 }),
          day('2026-01-02', { hrv_avg: null, bb_max: null, bb_min: 25 }),
          day('2026-01-03', { hrv_avg: 64, bb_max: 75, bb_min: null }),
        ]),
      ),
      http.get('*/api/v1/metrics/weekly-load', () =>
        HttpResponse.json([
          {
            week_start: '2025-12-22',
            duration_min: 240,
            distance_km: 30,
            sessions: 4,
            training_load: null,
          },
          {
            week_start: '2025-12-29',
            duration_min: 300,
            distance_km: 35,
            sessions: 4,
            training_load: null,
          },
        ]),
      ),
    );
    renderWithProviders(<ChartsPage />, { route: '/charts' });

    const hrv = await screen.findByRole('img', { name: 'HRV, ms' });
    expect(hrv.querySelector('.recharts-line')).not.toBeNull();
    expect(screen.getByRole('img', { name: 'Body Battery' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Training time per week, hours' })).toBeInTheDocument();

    // Sleep, resting HR and weekly load have no numbers at all.
    for (const title of ['Sleep, hours', 'Resting heart rate, bpm', 'Training load per week']) {
      const card = screen.getByRole('region', { name: title });
      expect(within(card).getByText('No data for this period.')).toBeVisible();
      expect(within(card).queryByRole('img')).toBeNull();
    }
  });

  it('shows one empty state when there is no data at all', async () => {
    server.use(
      http.get('*/api/v1/metrics/daily', () => HttpResponse.json([])),
      http.get('*/api/v1/metrics/weekly-load', () => HttpResponse.json([])),
    );
    renderWithProviders(<ChartsPage />, { route: '/charts' });
    expect(await screen.findByText(/No data yet/)).toBeVisible();
  });

  it('shows an error with retry when metrics fail to load', async () => {
    server.use(
      http.get('*/api/v1/metrics/daily', () =>
        HttpResponse.json(
          { error: { code: 'upstream_unavailable', message: 'x' } },
          { status: 502 },
        ),
      ),
    );
    renderWithProviders(<ChartsPage />, { route: '/charts' });
    expect(await screen.findByRole('button', { name: 'Try again' })).toBeVisible();
  });
});
