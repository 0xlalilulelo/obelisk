/**
 * Opt-in end-to-end check of the real client against a real local API over HTTP.
 * Skipped unless OBELISK_E2E_URL is set. Start the server with:
 *   DEV_AUTH_TOKEN=<test value> uv run python e2e/serve_fake.py   (in apps/api)
 * then run with OBELISK_E2E_URL=http://127.0.0.1:8765 and the same DEV_AUTH_TOKEN.
 */
// @vitest-environment node
import { createClient } from '@obelisk/api-client';
import type { ChatStreamEvent } from '@obelisk/types';
import { describe, expect, it } from 'vitest';

const baseUrl = process.env.OBELISK_E2E_URL ?? '';
const token = process.env.DEV_AUTH_TOKEN ?? '';

describe.skipIf(!baseUrl)('client against a live local API', () => {
  const api = createClient({ baseUrl, getToken: async () => token });
  let blockId = '';

  async function chat(message: string): Promise<ChatStreamEvent[]> {
    const events: ChatStreamEvent[] = [];
    await api.streamChat(blockId, message, (event) => events.push(event));
    return events;
  }
  const text = (events: ChatStreamEvent[]) =>
    events.flatMap((e) => (e.type === 'token' ? [e.text] : [])).join('');

  it('creates a profile and a Block with a plan', async () => {
    await api.upsertProfile({
      name: 'E2E Athlete',
      age: 34,
      bodyweight_lb: 175,
      estimated_1rm: { back_squat: 259, bench_press: 182, deadlift: 336 },
      primary_goals: ['strength'],
      equipment: 'full_gym',
      days_per_week: 4,
      injuries: [],
      primary_modality: 'hybrid',
    });
    const block = await api.createBlock({ name: 'E2E Block', goal: 'strength + aerobic base' });
    blockId = block.id;
    expect(block.plan_json?.waves.length).toBe(3);
    expect(block.pending_edit ?? null).toBeNull();
  });

  it('streams a whole reply over the real wire format', async () => {
    const events = await chat('What is my MAF cap?');
    expect(events[0]?.type).toBe('open');
    expect(events.at(-1)?.type).toBe('done');
    expect(text(events)).toContain('MAF cap');
  });

  it('gives sets, reps and weights for a week', async () => {
    const week = await api.getWeek(blockId, 1);
    expect(week.days).toHaveLength(7);
    const training = week.days.filter((d) => !d.is_rest_day);
    expect(training).toHaveLength(4);
    const mains = week.days.flatMap((d) => d.exercises).filter((e) => e.kind === 'main');
    expect(mains.length).toBeGreaterThan(0);
    expect(mains.every((e) => e.sets.every((s) => (s.weight_lb ?? 0) > 0))).toBe(true);
  });

  it('stages a change in one message and commits it on a later "yes"', async () => {
    const staged = await chat('Swap Friday deadlift for trap bar');
    const edit = staged.find((e) => e.type === 'plan_edit');
    expect(edit?.type === 'plan_edit' && edit.edit.diff).toContain('Trap Bar Deadlift');

    const waiting = await api.getBlock(blockId);
    expect(waiting.pending_edit?.diff).toContain('Weeks 1-4');
    expect(waiting.plan_json?.waves[0].training_maxes.trap_bar_deadlift).toBeUndefined();

    await chat('What is my MAF cap?'); // an unrelated message must not lose it
    expect((await api.getBlock(blockId)).pending_edit?.edit_id).toBe(waiting.pending_edit?.edit_id);

    const approved = await chat('Yes, go ahead');
    expect(text(approved)).toContain('Committed');
    const after = await api.getBlock(blockId);
    expect(after.pending_edit ?? null).toBeNull();
    expect(after.plan_json?.waves[0].training_maxes.trap_bar_deadlift).toBeGreaterThan(0);
  });

  it('reports a failed turn in plain words and keeps working afterwards', async () => {
    const failed = await chat('boom');
    const last = failed.at(-1);
    expect(last?.type).toBe('error');
    expect(last?.type === 'error' && last.message).toMatch(/try again/i);
    expect(last?.type === 'error' && last.message).not.toContain('scripted upstream failure');
    expect((await chat('Still there?')).at(-1)?.type).toBe('done');
  });
});
