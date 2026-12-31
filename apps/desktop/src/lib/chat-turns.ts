import { describeError } from '@obelisk/api-client';
import type { Block } from '@obelisk/types';
import { useQueryClient } from '@tanstack/react-query';
import { create } from 'zustand';

import { useApi } from './api';
import { invalidatePlanViews, queryKeys } from './queries';

/** A turn that did not complete: what went wrong, and the text to send again. */
export interface FailedTurn {
  message: string;
  text: string;
}

/** The message being answered right now in one Block, or the one that just failed. */
export interface ChatTurn {
  streaming: boolean;
  pendingUser: string | null;
  liveText: string;
  tools: readonly string[];
  failed: FailedTurn | null;
}

const IDLE: ChatTurn = {
  streaming: false,
  pendingUser: null,
  liveText: '',
  tools: [],
  failed: null,
};

interface ChatTurnsState {
  turns: Record<string, ChatTurn>;
  update: (blockId: string, change: (turn: ChatTurn) => ChatTurn) => void;
}

/**
 * In-flight chat turns, keyed by Block and kept outside the Coach tab. A reply keeps
 * streaming while the athlete looks at another tab or Block, so its progress and any
 * failure must belong to the Block it was sent in — not to whatever is on screen.
 */
export const useChatTurns = create<ChatTurnsState>((set) => ({
  turns: {},
  update: (blockId, change) =>
    set((state) => ({
      turns: { ...state.turns, [blockId]: change(state.turns[blockId] ?? IDLE) },
    })),
}));

export interface ChatTurnControls {
  turn: ChatTurn;
  /** Sends `text` to this Block's coach. False when it was empty or a reply is in progress. */
  send: (text: string) => Promise<boolean>;
  dismissFailure: () => void;
}

export function useChatTurn(blockId: string): ChatTurnControls {
  const api = useApi();
  const qc = useQueryClient();
  const turn = useChatTurns((state) => state.turns[blockId] ?? IDLE);

  async function send(rawText: string): Promise<boolean> {
    const text = rawText.trim();
    const { turns, update } = useChatTurns.getState();
    if (!text || turns[blockId]?.streaming) return false;

    update(blockId, () => ({ ...IDLE, streaming: true, pendingUser: text }));
    let failed: FailedTurn | null = null;
    try {
      await api.streamChat(blockId, text, (event) => {
        if (event.type === 'token') {
          update(blockId, (t) => ({ ...t, liveText: t.liveText + event.text }));
        } else if (event.type === 'tool_use') {
          update(blockId, (t) => ({ ...t, tools: [...t.tools, event.name] }));
        } else if (event.type === 'plan_edit') {
          // Show the proposed change straight away; the refetch below confirms it.
          qc.setQueryData<Block>(queryKeys.block(blockId), (block) =>
            block ? { ...block, pending_edit: event.edit } : block,
          );
        } else if (event.type === 'error') {
          failed = { message: event.message, text };
        }
      });
    } catch (error) {
      failed = { message: describeError(error), text };
    }
    // Load the saved conversation before dropping the live bubbles, so the reply
    // does not blink out between the two.
    await Promise.allSettled([
      qc.invalidateQueries({ queryKey: queryKeys.messages(blockId) }),
      qc.invalidateQueries({ queryKey: queryKeys.block(blockId) }),
    ]);
    invalidatePlanViews(qc, blockId);
    update(blockId, () => ({ ...IDLE, failed }));
    return true;
  }

  function dismissFailure(): void {
    useChatTurns.getState().update(blockId, (t) => ({ ...t, failed: null }));
  }

  return { turn, send, dismissFailure };
}
