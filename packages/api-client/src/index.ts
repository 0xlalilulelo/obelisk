/**
 * Typed Obelisk API client. Phase 1 is a thin hand-written fetch wrapper around
 * the /v1 surface plus an SSE reader for chat (ADR-006). A future task generates
 * the request/response layer from the OpenAPI spec; the shapes already live in
 * @obelisk/types so the swap is mechanical.
 */

import type {
  AnalyticsLifts,
  AthleteProfile,
  AthleteProfileInput,
  Block,
  BlockSummary,
  ChatMessage,
  ChatStreamEvent,
  CreateBlockInput,
  PlanResponse,
  PlanWeek,
  PrescribedSession,
} from '@obelisk/types';

import { ApiError, StreamInterruptedError } from './errors';
import { createSseParser } from './sse';

export { ApiError, StreamInterruptedError, describeError } from './errors';
export { createSseParser, parseFrame, type SseParser } from './sse';

export interface ClientConfig {
  baseUrl: string;
  /** Returns the current Clerk session JWT (or null when signed out). */
  getToken: () => Promise<string | null>;
}

/** Read FastAPI's `{ "detail": ... }` error body, falling back to the status text. */
async function errorDetail(resp: Response): Promise<string> {
  try {
    const body: unknown = await resp.json();
    const detail = (body as { detail?: unknown } | null)?.detail;
    if (typeof detail === 'string' && detail) return detail;
  } catch {
    /* non-JSON error body */
  }
  return resp.statusText || `Request failed (${resp.status})`;
}

export function createClient({ baseUrl, getToken }: ClientConfig) {
  async function authHeaders(): Promise<Record<string, string>> {
    const token = await getToken();
    return token ? { Authorization: `Bearer ${token}` } : {};
  }

  async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = {
      'Content-Type': 'application/json',
      ...(await authHeaders()),
      ...(init.headers ?? {}),
    };
    const resp = await fetch(`${baseUrl}${path}`, { ...init, headers });
    if (!resp.ok) throw new ApiError(resp.status, await errorDetail(resp));
    if (resp.status === 204) return undefined as T;
    return (await resp.json()) as T;
  }

  return {
    getProfile: () => request<AthleteProfile>('/v1/athlete/profile'),
    upsertProfile: (body: AthleteProfileInput) =>
      request<AthleteProfile>('/v1/athlete/profile', {
        method: 'POST',
        body: JSON.stringify(body),
      }),
    listBlocks: () => request<BlockSummary[]>('/v1/blocks'),
    getBlock: (id: string) => request<Block>(`/v1/blocks/${id}`),
    getPlan: (id: string) => request<PlanResponse>(`/v1/blocks/${id}/plan`),
    /** One plan week, every day expanded to concrete sets, reps and weights. */
    getWeek: (id: string, week: number) => request<PlanWeek>(`/v1/blocks/${id}/weeks/${week}`),
    /** The prescribed session for a calendar date (YYYY-MM-DD). */
    getSession: (id: string, isoDate: string) =>
      request<PrescribedSession>(`/v1/blocks/${id}/sessions/${isoDate}`),
    /** The newest `limit` messages of the conversation, oldest first. */
    getMessages: (id: string, limit = 100) =>
      request<{ messages: ChatMessage[]; total: number; limit: number; offset: number }>(
        `/v1/blocks/${id}/messages?limit=${limit}&latest=true`,
      ),
    createBlock: (body: CreateBlockInput) =>
      request<Block>('/v1/blocks', { method: 'POST', body: JSON.stringify(body) }),
    commitEdit: (blockId: string, editId: string) =>
      request<Block>(`/v1/blocks/${blockId}/edits/${editId}/commit`, { method: 'POST' }),
    rejectEdit: (blockId: string, editId: string) =>
      request<unknown>(`/v1/blocks/${blockId}/edits/${editId}/reject`, { method: 'POST' }),
    getArtifactUrl: (blockId: string, kind: string) =>
      request<{ kind: string; url: string; version: number }>(
        `/v1/blocks/${blockId}/artifact/${kind}`,
      ),
    getLiftAnalytics: () => request<AnalyticsLifts>('/v1/athlete/analytics/lifts'),

    /**
     * Stream a chat turn over SSE, invoking onEvent for each parsed event.
     * Rejects with ApiError if the request is refused, and with
     * StreamInterruptedError if the stream closes before a `done` or `error` event.
     */
    async streamChat(
      blockId: string,
      message: string,
      onEvent: (event: ChatStreamEvent) => void,
      signal?: AbortSignal,
    ): Promise<void> {
      const headers = {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        ...(await authHeaders()),
      };
      const resp = await fetch(`${baseUrl}/v1/blocks/${blockId}/chat`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ message }),
        signal,
      });
      if (!resp.ok) throw new ApiError(resp.status, await errorDetail(resp));
      if (!resp.body) throw new StreamInterruptedError();

      let finished = false;
      const parser = createSseParser((event) => {
        if (event.type === 'done' || event.type === 'error') finished = true;
        onEvent(event);
      });
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        parser.push(decoder.decode(value, { stream: true }));
      }
      parser.push(decoder.decode());
      parser.end();
      if (!finished) throw new StreamInterruptedError();
    },
  };
}

export type ObeliskClient = ReturnType<typeof createClient>;
