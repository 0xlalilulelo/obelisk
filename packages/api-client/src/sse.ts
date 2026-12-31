/**
 * Server-Sent Events parsing for the chat stream (ADR-006).
 *
 * The SSE spec allows lines to end in LF, CRLF or a lone CR, and a network chunk
 * can end anywhere — including between a CR and its LF. This parser accepts all
 * of that, so the client keeps working whatever the server or a proxy emits.
 */

import type { ChatStreamEvent, SseDone, SsePlanEdit } from '@obelisk/types';

export interface SseParser {
  /** Feed decoded text as it arrives. */
  push: (chunk: string) => void;
  /** Call once the stream closes, to flush a final frame with no trailing blank line. */
  end: () => void;
}

export function createSseParser(onEvent: (event: ChatStreamEvent) => void): SseParser {
  let buffer = '';

  function drain(final: boolean): void {
    // A trailing CR may be the first half of a CRLF split across chunks: hold it back.
    const held = !final && buffer.endsWith('\r') ? '\r' : '';
    const text = buffer.slice(0, buffer.length - held.length).replace(/\r\n?/g, '\n');
    const frames = text.split('\n\n');
    const rest = frames.pop() ?? '';
    for (const frame of frames) emit(frame);
    if (final) {
      emit(rest);
      buffer = '';
    } else {
      buffer = rest + held;
    }
  }

  function emit(frame: string): void {
    const parsed = parseFrame(frame);
    if (parsed) onEvent(parsed);
  }

  return {
    push(chunk: string): void {
      buffer += chunk;
      drain(false);
    },
    end(): void {
      drain(true);
    },
  };
}

/** Parse one SSE frame. Comments (keep-alive pings) and malformed frames yield null. */
export function parseFrame(frame: string): ChatStreamEvent | null {
  let event = 'message';
  const dataLines: string[] = [];
  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''));
  }
  if (dataLines.length === 0) return null;
  let data: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(dataLines.join('\n'));
    if (typeof parsed !== 'object' || parsed === null) return null;
    data = parsed as Record<string, unknown>;
  } catch {
    return null;
  }
  switch (event) {
    case 'open':
      return { type: 'open', block_id: String(data.block_id) };
    case 'tool_use':
      return { type: 'tool_use', name: String(data.name) };
    case 'token':
      return { type: 'token', text: String(data.text) };
    case 'plan_edit':
      return { type: 'plan_edit', edit: data as unknown as SsePlanEdit };
    case 'done':
      return { type: 'done', done: data as unknown as SseDone };
    case 'error':
      return { type: 'error', message: String(data.message) };
    default:
      return null;
  }
}
