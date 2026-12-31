import {
  ApiError,
  StreamInterruptedError,
  createClient,
  createSseParser,
  describeError,
} from '@obelisk/api-client';
import type { ChatStreamEvent } from '@obelisk/types';
import { afterEach, describe, expect, it, vi } from 'vitest';

const FRAMES = [
  ['open', { block_id: 'b1' }],
  ['tool_use', { name: 'swap_lift' }],
  ['token', { text: 'Staged the swap ' }],
  ['token', { text: '— approve?' }],
  ['plan_edit', { edit_id: 'e1', diff: 'PROPOSED CHANGES' }],
  ['done', { message_id: 'm1', cost_usd: 0.01, tokens_in: 1, tokens_out: 2, latency_ms: 3 }],
] as const;

function wire(sep: string): string {
  return FRAMES.map(
    ([event, data]) => `event: ${event}${sep}data: ${JSON.stringify(data)}${sep}${sep}`,
  ).join('');
}

function parseInChunks(text: string, size: number): ChatStreamEvent[] {
  const events: ChatStreamEvent[] = [];
  const parser = createSseParser((e) => events.push(e));
  for (let i = 0; i < text.length; i += size) parser.push(text.slice(i, i + size));
  parser.end();
  return events;
}

describe('createSseParser', () => {
  it.each([
    ['LF', '\n'],
    ['CRLF', '\r\n'],
    ['CR', '\r'],
  ])('parses every event with %s line endings', (_name, sep) => {
    const events = parseInChunks(wire(sep), 4096);
    expect(events.map((e) => e.type)).toEqual(FRAMES.map(([type]) => type));
    expect(events[4]).toEqual({
      type: 'plan_edit',
      edit: { edit_id: 'e1', diff: 'PROPOSED CHANGES' },
    });
  });

  it.each([1, 2, 3, 7, 16])('gives the same result when chunks are %d characters', (size) => {
    for (const sep of ['\n', '\r\n']) {
      const events = parseInChunks(wire(sep), size);
      expect(events.map((e) => e.type)).toEqual(FRAMES.map(([type]) => type));
      const text = events.flatMap((e) => (e.type === 'token' ? [e.text] : [])).join('');
      expect(text).toBe('Staged the swap — approve?');
    }
  });

  it('ignores keep-alive comments, unknown events and malformed data', () => {
    const noise =
      ': ping - 2026-01-01\r\n\r\n' +
      'event: mystery\r\ndata: {"x":1}\r\n\r\n' +
      'event: token\r\ndata: {not json\r\n\r\n' +
      'event: token\r\ndata: {"text":"ok"}\r\n\r\n';
    expect(parseInChunks(noise, 5)).toEqual([{ type: 'token', text: 'ok' }]);
  });

  it('flushes a final frame that has no trailing blank line', () => {
    expect(parseInChunks('event: token\ndata: {"text":"tail"}', 8)).toEqual([
      { type: 'token', text: 'tail' },
    ]);
  });
});

function streamResponse(body: string, status = 200, splitAt = 23): Response {
  const bytes = new TextEncoder().encode(body);
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      // Two chunks, so a multi-byte character or a CRLF can straddle them.
      controller.enqueue(bytes.slice(0, splitAt));
      controller.enqueue(bytes.slice(splitAt));
      controller.close();
    },
  });
  return new Response(stream, { status, headers: { 'Content-Type': 'text/event-stream' } });
}

describe('streamChat', () => {
  const client = createClient({ baseUrl: 'http://api.test', getToken: async () => 'tok' });
  afterEach(() => vi.unstubAllGlobals());

  it('delivers the events of a complete CRLF stream', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => streamResponse(wire('\r\n'))),
    );
    const events: ChatStreamEvent[] = [];
    await client.streamChat('b1', 'hi', (e) => events.push(e));
    expect(events.map((e) => e.type)).toEqual(FRAMES.map(([type]) => type));
  });

  it('survives a chunk boundary inside a multi-byte character or a CRLF', async () => {
    const body =
      'event: token\r\ndata: {"text":"Deadlift — main"}\r\n\r\n' +
      'event: done\r\ndata: {"message_id":"m1","cost_usd":0,"tokens_in":1,"tokens_out":1,"latency_ms":1}\r\n\r\n';
    const bytes = new TextEncoder().encode(body);
    const dash = bytes.indexOf(0xe2); // first byte of the three-byte em dash
    const crlf = bytes.indexOf(0x0d); // the CR of the first CRLF
    expect(dash).toBeGreaterThan(0);
    for (const splitAt of [dash + 1, dash + 2, crlf + 1]) {
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => streamResponse(body, 200, splitAt)),
      );
      const events: ChatStreamEvent[] = [];
      await client.streamChat('b1', 'hi', (e) => events.push(e));
      expect(events[0]).toEqual({ type: 'token', text: 'Deadlift — main' });
      expect(events.map((e) => e.type)).toEqual(['token', 'done']);
    }
  });

  it('rejects when the stream ends before the coach finished', async () => {
    const cut = 'event: open\ndata: {"block_id":"b1"}\n\nevent: token\ndata: {"text":"Half a"}\n\n';
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => streamResponse(cut)),
    );
    await expect(client.streamChat('b1', 'hi', () => undefined)).rejects.toBeInstanceOf(
      StreamInterruptedError,
    );
  });

  it('treats a server-reported error as a finished stream, not a dropped one', async () => {
    const failed =
      'event: open\ndata: {"block_id":"b1"}\n\nevent: error\ndata: {"message":"nope"}\n\n';
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => streamResponse(failed)),
    );
    const events: ChatStreamEvent[] = [];
    await client.streamChat('b1', 'hi', (e) => events.push(e));
    expect(events.at(-1)).toEqual({ type: 'error', message: 'nope' });
  });

  it('rejects with the server detail when the request is refused', async () => {
    const refused = new Response(JSON.stringify({ detail: 'Block not found' }), { status: 404 });
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => refused),
    );
    await expect(client.streamChat('b1', 'hi', () => undefined)).rejects.toMatchObject({
      status: 404,
      message: 'Block not found',
    });
  });
});

describe('describeError', () => {
  it.each([
    [new TypeError('Failed to fetch'), /reach the server/],
    [new ApiError(401, 'Unauthorized'), /session has expired/],
    [new ApiError(429, 'Rate limit exceeded: 20 per 1 minute'), /Wait a minute/],
    [
      new ApiError(429, "You've reached today's coaching limit. It resets at midnight UTC."),
      /today's coaching limit/,
    ],
    [new ApiError(500, 'Internal Server Error'), /server had a problem/],
    [new ApiError(422, 'Profile needs a bodyweight before the coach can plan.'), /bodyweight/],
    [new StreamInterruptedError(), /connection dropped/],
    ['weird', /Something went wrong/],
  ])('explains %s in plain words', (error, expected) => {
    expect(describeError(error)).toMatch(expected);
  });

  it('never shows a raw stack or object', () => {
    expect(describeError({ code: 1 })).toBe('Something went wrong. Try again.');
  });
});
