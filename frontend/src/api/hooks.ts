import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { applyLanguage } from '../i18n';
import { ApiError, apiRequest } from './client';
import type {
  ActivitySummary,
  DailyMetric,
  Goal,
  HealthConstraint,
  IsoDate,
  Job,
  JobAccepted,
  JobId,
  Me,
  PlanSessionItem,
  Profile,
  ProfilePatch,
  PutGarminRequest,
  PutGarminResponse,
  PutOpenAIRequest,
  PutOpenAIResponse,
  Readiness,
  ResetRequest,
  SettingsPatch,
  UploadAccepted,
  WeeklyLoad,
} from './types';

export const queryKeys = {
  me: ['me'] as const,
  profile: ['profile'] as const,
  constraints: ['health', 'constraints'] as const,
  goal: ['goals', 'active'] as const,
  plan: (from: IsoDate, to: IsoDate) => ['plan', 'sessions', from, to] as const,
  daily: (from: IsoDate, to: IsoDate) => ['metrics', 'daily', from, to] as const,
  weeklyLoad: (weeks: number) => ['metrics', 'weekly-load', weeks] as const,
  activities: (limit: number) => ['activities', limit] as const,
  readiness: ['readiness', 'today'] as const,
  job: (id: JobId) => ['jobs', id] as const,
};

// --- me / settings / credentials ---------------------------------------

/**
 * The language saved on the server wins over Telegram's client language. It is applied here,
 * before /me resolves, so the app behind SessionGate mounts already in that language.
 */
async function fetchMe(): Promise<Me> {
  const me = await apiRequest<Me>('/me');
  await applyLanguage(me.user.language);
  return me;
}

export function useMe() {
  return useQuery({ queryKey: queryKeys.me, queryFn: fetchMe });
}

export function useUpdateSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: SettingsPatch) =>
      apiRequest<Me>('/me/settings', { method: 'PATCH', body: patch }),
    onSuccess: (me) => qc.setQueryData(queryKeys.me, me),
  });
}

/**
 * Start over: the server clears profile, goal, plan, chat, check-ins, health notes and documents
 * (keys and Garmin data stay) and answers with the fresh /me. Every cached query is now stale.
 */
export function useStartOver() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => {
      const body: ResetRequest = { scope: 'start_over' };
      return apiRequest<Me>('/me/reset', { method: 'POST', body });
    },
    onSuccess: async (me) => {
      // Off-screen data (profile, plan...) would otherwise flash its old values on the next visit.
      qc.removeQueries({ type: 'inactive' });
      qc.setQueryData(queryKeys.me, me);
      await qc.invalidateQueries();
    },
  });
}

/**
 * Delete all data, the account included (204). /me then answers 403 start_bot_first, so resetting
 * the cache sends SessionGate back through loading to its "start the bot first" screen.
 */
export function useDeleteAllData() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => {
      const body: ResetRequest = { scope: 'delete_all' };
      return apiRequest<void>('/me/reset', { method: 'POST', body });
    },
    onSuccess: () => qc.resetQueries(),
  });
}

export function usePutOpenAIKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (req: PutOpenAIRequest) =>
      apiRequest<PutOpenAIResponse>('/credentials/openai', { method: 'PUT', body: req }),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.me }),
  });
}

export function useDeleteOpenAIKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<void>('/credentials/openai', { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.me }),
  });
}

export function usePutGarminKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (req: PutGarminRequest) =>
      apiRequest<PutGarminResponse>('/credentials/garmin', { method: 'PUT', body: req }),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.me }),
  });
}

export function useDeleteGarminKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<void>('/credentials/garmin', { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.me }),
  });
}

export function useSyncNow() {
  return useMutation({
    mutationFn: () => apiRequest<JobAccepted>('/sync', { method: 'POST' }),
  });
}

// --- jobs / uploads ----------------------------------------------------

export function useUpload() {
  return useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append('file', file);
      return apiRequest<UploadAccepted>('/uploads', { method: 'POST', body: form });
    },
  });
}

const JOB_POLL_MS = 2000;

/** Polls a job until it is done or failed. Disabled while id is null. */
export function useJob(id: JobId | null) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: queryKeys.job(id ?? -1),
    queryFn: async () => {
      const job = await apiRequest<Job>(`/jobs/${id}`);
      if (job.status === 'done' && job.kind === 'garmin_sync') {
        void qc.invalidateQueries({ queryKey: queryKeys.me });
      }
      return job;
    },
    enabled: id !== null,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === 'done' || status === 'failed' ? false : JOB_POLL_MS;
    },
  });
}

// --- profile / health --------------------------------------------------

export function useProfile() {
  return useQuery({ queryKey: queryKeys.profile, queryFn: () => apiRequest<Profile>('/profile') });
}

export function useUpdateProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: ProfilePatch) =>
      apiRequest<Profile>('/profile', { method: 'PATCH', body: patch }),
    onSuccess: (profile) => {
      qc.setQueryData(queryKeys.profile, profile);
      // Health edits re-extract constraints on the server.
      void qc.invalidateQueries({ queryKey: queryKeys.constraints });
    },
  });
}

export function useConstraints() {
  return useQuery({
    queryKey: queryKeys.constraints,
    queryFn: () => apiRequest<HealthConstraint[]>('/health/constraints'),
  });
}

export function useToggleConstraint() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, active }: { id: number; active: boolean }) =>
      apiRequest<HealthConstraint>(`/health/constraints/${id}`, {
        method: 'PATCH',
        body: { active },
      }),
    onSuccess: (updated) =>
      qc.setQueryData<HealthConstraint[]>(queryKeys.constraints, (old) =>
        old?.map((c) => (c.id === updated.id ? updated : c)),
      ),
  });
}

// --- goals / plan / metrics --------------------------------------------

/** Active goal, or null when the user has none yet (the API answers 404). */
export function useActiveGoal() {
  return useQuery({
    queryKey: queryKeys.goal,
    queryFn: async () => {
      try {
        return await apiRequest<Goal>('/goals/active');
      } catch (error) {
        if (error instanceof ApiError && error.code === 'not_found') return null;
        throw error;
      }
    },
  });
}

export function usePlanSessions(from: IsoDate, to: IsoDate) {
  return useQuery({
    queryKey: queryKeys.plan(from, to),
    queryFn: () =>
      apiRequest<PlanSessionItem[]>(
        `/plan/sessions?${new URLSearchParams({ from, to }).toString()}`,
      ),
  });
}

export function useDailyMetrics(from: IsoDate, to: IsoDate) {
  return useQuery({
    queryKey: queryKeys.daily(from, to),
    queryFn: () =>
      apiRequest<DailyMetric[]>(`/metrics/daily?${new URLSearchParams({ from, to }).toString()}`),
  });
}

export function useWeeklyLoad(weeks = 12) {
  return useQuery({
    queryKey: queryKeys.weeklyLoad(weeks),
    queryFn: () => apiRequest<WeeklyLoad[]>(`/metrics/weekly-load?weeks=${weeks}`),
  });
}

export function useActivities(limit = 5) {
  return useQuery({
    queryKey: queryKeys.activities(limit),
    queryFn: () => apiRequest<ActivitySummary[]>(`/activities?limit=${limit}`),
  });
}

export function useReadiness() {
  return useQuery({
    queryKey: queryKeys.readiness,
    queryFn: () => apiRequest<Readiness>('/readiness/today'),
  });
}
