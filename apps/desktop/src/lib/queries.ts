import { ApiError } from '@obelisk/api-client';
import type { AthleteProfileInput, CreateBlockInput } from '@obelisk/types';
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import { useApi } from './api';
import { localIsoDate } from './plan';

export const queryKeys = {
  profile: ['profile'] as const,
  blocks: ['blocks'] as const,
  block: (id: string) => ['block', id] as const,
  plan: (id: string) => ['plan', id] as const,
  messages: (id: string) => ['messages', id] as const,
  /** Prefix for every expanded week of a Block — invalidate it when the plan changes. */
  weeks: (id: string) => ['week', id] as const,
  week: (id: string, week: number) => ['week', id, week] as const,
  sessions: (id: string) => ['session', id] as const,
  session: (id: string, isoDate: string) => ['session', id, isoDate] as const,
  liftAnalytics: ['analytics', 'lifts'] as const,
};

export function useProfile() {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.profile,
    // Only "no profile yet" means null. A network or server failure must surface as
    // an error, or a returning athlete looks like a brand-new one.
    queryFn: async () => {
      try {
        return await api.getProfile();
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
  });
}

export function useUpsertProfile() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: AthleteProfileInput) => api.upsertProfile(body),
    onSuccess: (profile) => qc.setQueryData(queryKeys.profile, profile),
  });
}

export function useBlocks() {
  const api = useApi();
  return useQuery({ queryKey: queryKeys.blocks, queryFn: () => api.listBlocks() });
}

export function useLiftAnalytics() {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.liftAnalytics,
    queryFn: () => api.getLiftAnalytics(),
  });
}

export function useBlock(id: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: id ? queryKeys.block(id) : ['block', 'none'],
    queryFn: () => api.getBlock(id as string),
    enabled: !!id,
  });
}

/** One plan week with concrete sets, reps and weights. */
export function useWeek(id: string | null, week: number) {
  const api = useApi();
  return useQuery({
    queryKey: id ? queryKeys.week(id, week) : ['week', 'none'],
    queryFn: () => api.getWeek(id as string, week),
    enabled: !!id && week >= 1,
  });
}

/** Today's local date (YYYY-MM-DD), kept current when the app is left open overnight. */
export function useLocalDate(): string {
  const [today, setToday] = useState(localIsoDate);
  useEffect(() => {
    const check = () => setToday(localIsoDate());
    const timer = window.setInterval(check, 60_000);
    window.addEventListener('focus', check);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('focus', check);
    };
  }, []);
  return today;
}

/** Today's prescribed session. Null when the Block has nothing scheduled to show. */
export function useTodaySession(id: string | null) {
  const api = useApi();
  const today = useLocalDate();
  return useQuery({
    queryKey: id ? queryKeys.session(id, today) : ['session', 'none'],
    queryFn: async () => {
      try {
        return await api.getSession(id as string, today);
      } catch (error) {
        // 404 = no plan yet, 409 = no start date: both simply mean "nothing today".
        if (error instanceof ApiError && (error.status === 404 || error.status === 409)) {
          return null;
        }
        throw error;
      }
    },
    enabled: !!id,
  });
}

export function useMessages(id: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: id ? queryKeys.messages(id) : ['messages', 'none'],
    queryFn: () => api.getMessages(id as string),
    enabled: !!id,
  });
}

export function useCreateBlock() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateBlockInput) => api.createBlock(body),
    onSuccess: (block) => {
      qc.invalidateQueries({ queryKey: queryKeys.blocks });
      qc.setQueryData(queryKeys.block(block.id), block);
    },
  });
}

/** Called with the error when accepting or declining did not go through. */
type FailureHandler = (error: unknown) => void;

// `onFailure` is passed to the hook, not to mutate(): the panel that started the
// request may already be gone (someone else resolved the change), and the athlete
// must still be told that their click did nothing.
export function useCommitEdit(blockId: string, onFailure?: FailureHandler) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (editId: string) => api.commitEdit(blockId, editId),
    onSuccess: (block) => {
      qc.setQueryData(queryKeys.block(blockId), block);
      invalidatePlanViews(qc, blockId);
    },
    onError: (error) => {
      onFailure?.(error);
      // Someone (the coach, another device) may have resolved it first: re-read the truth.
      return qc.invalidateQueries({ queryKey: queryKeys.block(blockId) });
    },
  });
}

export function useRejectEdit(blockId: string, onFailure?: FailureHandler) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (editId: string) => api.rejectEdit(blockId, editId),
    onError: (error) => onFailure?.(error),
    onSettled: () => qc.invalidateQueries({ queryKey: queryKeys.block(blockId) }),
  });
}

/** Everything derived from the stored plan; refresh after the plan changes. */
export function invalidatePlanViews(qc: QueryClient, blockId: string): void {
  void qc.invalidateQueries({ queryKey: queryKeys.plan(blockId) });
  void qc.invalidateQueries({ queryKey: queryKeys.weeks(blockId) });
  void qc.invalidateQueries({ queryKey: queryKeys.sessions(blockId) });
}
