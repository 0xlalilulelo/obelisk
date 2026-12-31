import { ApiError, StreamInterruptedError, type ObeliskClient } from '@obelisk/api-client';
import type { Block, ChatStreamEvent, PlanWeek } from '@obelisk/types';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactElement } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useChatTurns } from '@/lib/chat-turns';
import { useAppStore } from '@/lib/store';

import { CoachTab } from './center/CoachTab';
import { PlanTab } from './center/PlanTab';
import { SettingsTab } from './center/SettingsTab';
import { NewBlockModal } from './NewBlockModal';
import { RightPane } from './right/RightPane';

const api = {
  getProfile: vi.fn(),
  getBlock: vi.fn(),
  getWeek: vi.fn(),
  getSession: vi.fn(),
  getMessages: vi.fn(),
  streamChat: vi.fn(),
  commitEdit: vi.fn(),
  rejectEdit: vi.fn(),
};

vi.mock('@/lib/api', () => ({ useApi: () => api as unknown as ObeliskClient }));
vi.mock('@clerk/clerk-react', () => ({
  useUser: () => ({ user: null }),
  useClerk: () => ({ signOut: vi.fn() }),
}));

const PLAN = {
  title: 'Crucible-25',
  subtitle: '',
  goals: [],
  program_model: 'hybrid_531',
  maf_cap_bpm: 146,
  training_maxes: [],
  nutrition: {
    calories_low: 2600,
    calories_high: 3000,
    protein_g: 175,
    carbs_by_day: {},
    fat_floor_g: 70,
    notes: [],
  },
  day_template: [],
  waves: [1, 2, 3].map((n) => ({
    wave_num: n,
    week_range: `Wk ${n * 4 - 3}-${n * 4}`,
    training_maxes: {},
  })),
  week_overrides: {},
};

function block(overrides: Partial<Block> = {}): Block {
  return {
    id: 'b1',
    athlete_id: 'a1',
    name: 'Crucible-25',
    goal: 'strength',
    program_model: 'hybrid_531',
    phase: 'active',
    start_date: '2020-01-06',
    plan_json: PLAN as unknown as Block['plan_json'],
    pending_edit: null,
    created_at: '',
    updated_at: '',
    ...overrides,
  };
}

function week(n: number): PlanWeek {
  const rest = (day: string) => ({ day, session_title: 'Rest', is_rest_day: true, exercises: [] });
  return {
    block_id: 'b1',
    global_week: n,
    total_weeks: 12,
    week_in_wave: ((n - 1) % 4) + 1,
    wave_num: Math.floor((n - 1) / 4) + 1,
    phase: 'Strength',
    label: n === 4 ? 'Deload' : `Week ${n}`,
    is_deload: n === 4,
    days: [
      {
        day: 'Mon',
        session_title: 'Strength A',
        is_rest_day: false,
        exercises: [
          {
            label: 'Back Squat — main',
            kind: 'main',
            lift_key: 'back_squat',
            rest_default_sec: 180,
            sets: [
              { set_index: 1, pct: 0.65, reps: 5, amrap: false, weight_lb: 140 + n * 5 },
              { set_index: 2, pct: 0.85, reps: 5, amrap: true, weight_lb: 180 + n * 5 },
            ],
          },
          {
            label: 'Loaded carry',
            kind: 'note',
            note: 'Farmer carry 2×65# — 4×40 m',
            rest_default_sec: 90,
            sets: [],
          },
        ],
      },
      ...['Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map(rest),
    ],
  };
}

function renderWithQuery(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrap = (node: ReactElement) => (
    <QueryClientProvider client={client}>{node}</QueryClientProvider>
  );
  const view = render(wrap(ui));
  return { ...view, client, rerender: (node: ReactElement) => view.rerender(wrap(node)) };
}

/** A reply that stays in progress until the test settles it. */
function pendingReply() {
  let fail: (error: unknown) => void = () => undefined;
  const promise = new Promise<void>((_resolve, reject) => {
    fail = reject;
  });
  return { promise, fail };
}

beforeEach(() => {
  vi.clearAllMocks();
  useChatTurns.setState({ turns: {} });
  useAppStore.setState({ activeBlockId: 'b1', activeTab: 'plan', newBlockOpen: false });
  api.getProfile.mockRejectedValue(new ApiError(404, 'Profile not found'));
  api.getBlock.mockResolvedValue(block());
  api.getWeek.mockImplementation(async (_id: string, n: number) => week(n));
  api.getSession.mockResolvedValue(null);
  api.getMessages.mockResolvedValue({ messages: [], total: 0, limit: 50, offset: 0 });
});

describe('Plan tab', () => {
  it('shows sets, reps and weights, and follows the selected week', async () => {
    renderWithQuery(<PlanTab blockId="b1" />);
    // The Block started years ago, so the plan opens on its final week.
    await screen.findByText(/Week 12 of 12/);
    fireEvent.click(screen.getByRole('button', { name: /Mon/ }));
    expect(await screen.findByText('Back Squat — main')).toBeInTheDocument();
    expect(screen.getByText('240 lb')).toBeInTheDocument();
    expect(screen.getByText('5+')).toBeInTheDocument();
    expect(screen.getByText('85%')).toBeInTheDocument();
    expect(screen.getByText('Farmer carry 2×65# — 4×40 m')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Week 4' }));
    await screen.findByText(/Week 4 of 12.*\(deload\)/);
    expect(screen.getByText('200 lb')).toBeInTheDocument();
    expect(api.getWeek).toHaveBeenCalledWith('b1', 4);
  });

  it('says so, with a way to retry, when the week cannot be loaded', async () => {
    api.getWeek.mockRejectedValue(new ApiError(500, 'Internal Server Error'));
    renderWithQuery(<PlanTab blockId="b1" />);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/Couldn't load week 12/);
    expect(alert).toHaveTextContent(/server had a problem/);
    api.getWeek.mockImplementation(async (_id: string, n: number) => week(n));
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await screen.findByText(/Week 12 of 12/);
  });
});

async function sendMessage(text: string) {
  const box = await screen.findByLabelText('Message the coach');
  fireEvent.change(box, { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
}

describe('Plan tab after it has loaded', () => {
  it('keeps the week on screen when a background refresh fails', async () => {
    const { client } = renderWithQuery(<PlanTab blockId="b1" />);
    await screen.findByText(/Week 12 of 12/);
    fireEvent.click(screen.getByRole('button', { name: /Mon/ }));
    expect(await screen.findByText('240 lb')).toBeInTheDocument();

    api.getWeek.mockRejectedValue(new TypeError('Failed to fetch'));
    api.getBlock.mockRejectedValue(new TypeError('Failed to fetch'));
    await act(async () => {
      await client.invalidateQueries();
      // React Query tells components about the failure on a later tick: wait for it,
      // or the assertions below would run against the screen from before the failure.
      await new Promise((resolve) => setTimeout(resolve, 25));
    });
    expect(client.getQueryState(['week', 'b1', 12])?.status).toBe('error');
    expect(screen.getByText('240 lb')).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't load/)).not.toBeInTheDocument();
  });
});

describe('Coach tab', () => {
  it('keeps a failed message on screen and resends it on request', async () => {
    api.streamChat.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    renderWithQuery(<CoachTab blockId="b1" />);
    await sendMessage('Swap my deadlift');

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/Can't reach the server/);
    expect(screen.getByText(/Your message: “Swap my deadlift”/)).toBeInTheDocument();

    api.streamChat.mockResolvedValueOnce(undefined);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(api.streamChat).toHaveBeenCalledTimes(2));
    expect(api.streamChat.mock.calls[1][1]).toBe('Swap my deadlift');
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });

  it('shows an error the server reports mid-reply instead of dropping it', async () => {
    api.streamChat.mockImplementationOnce(
      async (_id: string, _text: string, onEvent: (e: ChatStreamEvent) => void) => {
        onEvent({ type: 'open', block_id: 'b1' });
        onEvent({ type: 'error', message: "The coach couldn't finish that reply." });
      },
    );
    renderWithQuery(<CoachTab blockId="b1" />);
    await sendMessage('hello');
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't finish that reply/);
  });

  it('explains a dropped connection', async () => {
    api.streamChat.mockRejectedValueOnce(new StreamInterruptedError());
    renderWithQuery(<CoachTab blockId="b1" />);
    await sendMessage('hello');
    expect(await screen.findByRole('alert')).toHaveTextContent(/connection dropped/);
  });
});

describe('Coach tab while a reply is in progress', () => {
  it('keeps the failure when you look at another tab and come back', async () => {
    const reply = pendingReply();
    api.streamChat.mockReturnValueOnce(reply.promise);
    const first = renderWithQuery(<CoachTab blockId="b1" />);
    await sendMessage('Swap my deadlift');
    first.unmount(); // the athlete opens the Plan tab mid-reply

    const second = renderWithQuery(<CoachTab blockId="b1" />);
    expect(await screen.findByText('Swap my deadlift')).toBeInTheDocument();
    // A second message cannot be sent on top of the reply still in progress.
    const box = screen.getByLabelText('Message the coach');
    fireEvent.change(box, { target: { value: 'And my squat' } });
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(api.streamChat).toHaveBeenCalledTimes(1);
    second.unmount();

    await act(async () => reply.fail(new StreamInterruptedError()));
    renderWithQuery(<CoachTab blockId="b1" />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/connection dropped/);
    expect(screen.getByText(/Your message: “Swap my deadlift”/)).toBeInTheDocument();
  });

  it('shows a failure only in the Block it was sent in, and retries it there', async () => {
    const reply = pendingReply();
    api.streamChat.mockReturnValueOnce(reply.promise);
    const view = renderWithQuery(<CoachTab blockId="b1" />);
    await sendMessage('Swap my deadlift');

    view.rerender(<CoachTab blockId="b2" />); // switch Blocks mid-reply
    expect(screen.queryByText('Swap my deadlift')).not.toBeInTheDocument(); // no stray bubble
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled(); // nothing typed here
    await act(async () => reply.fail(new TypeError('Failed to fetch')));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByText('Swap my deadlift')).not.toBeInTheDocument();

    view.rerender(<CoachTab blockId="b1" />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Can't reach the server/);
    api.streamChat.mockResolvedValueOnce(undefined);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(api.streamChat).toHaveBeenCalledTimes(2));
    expect(api.streamChat.mock.calls[1].slice(0, 2)).toEqual(['b1', 'Swap my deadlift']);
  });
});

describe('Profile that fails to load', () => {
  it('is not mistaken for a new athlete in Settings', async () => {
    api.getProfile.mockRejectedValue(new ApiError(500, 'boom'));
    renderWithQuery(<SettingsTab />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Couldn't load your profile/);
    expect(screen.queryByText('No profile yet.')).not.toBeInTheDocument();
  });

  it('stops the new-Block wizard instead of overwriting the saved profile', async () => {
    api.getProfile.mockRejectedValue(new TypeError('Failed to fetch'));
    useAppStore.setState({ newBlockOpen: true });
    renderWithQuery(<NewBlockModal />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Couldn't load your profile/);
    expect(screen.queryByRole('button', { name: 'Continue' })).not.toBeInTheDocument();
  });

  it('lets a brand-new athlete start the wizard', async () => {
    useAppStore.setState({ newBlockOpen: true });
    renderWithQuery(<NewBlockModal />);
    expect(await screen.findByRole('button', { name: 'Continue' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('Approval panel', () => {
  const DIFF =
    'PROPOSED CHANGES — 1 change(s): Weeks 1-4 · Fri.\n\n' +
    '  • Weeks 1-4 · Fri\n      was:  Deadlift — main\n      will: Trap Bar Deadlift — main\n';

  it('shows a change the server says is awaiting approval, even after a reload', async () => {
    api.getBlock.mockResolvedValue(block({ pending_edit: { edit_id: 'e1', diff: DIFF } }));
    renderWithQuery(<RightPane />);
    expect(await screen.findByText('Proposed Change')).toBeInTheDocument();
    expect(screen.getByText('Weeks 1-4 · Fri')).toBeInTheDocument();
    expect(screen.getByText('Trap Bar Deadlift — main')).toBeInTheDocument();
  });

  it('closes once the change is accepted', async () => {
    api.getBlock.mockResolvedValue(block({ pending_edit: { edit_id: 'e1', diff: DIFF } }));
    api.commitEdit.mockResolvedValue(block());
    renderWithQuery(<RightPane />);
    fireEvent.click(await screen.findByRole('button', { name: /Accept Change/ }));
    await waitFor(() => expect(screen.queryByText('Proposed Change')).not.toBeInTheDocument());
    expect(api.commitEdit).toHaveBeenCalledWith('b1', 'e1');
  });

  it('stays open and explains when accepting fails', async () => {
    api.getBlock.mockResolvedValue(block({ pending_edit: { edit_id: 'e1', diff: DIFF } }));
    api.commitEdit.mockRejectedValue(new TypeError('Failed to fetch'));
    renderWithQuery(<RightPane />);
    fireEvent.click(await screen.findByRole('button', { name: /Accept Change/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/didn't go through/);
    expect(screen.getByText('Proposed Change')).toBeInTheDocument();
  });

  it('says so when the change was already resolved somewhere else', async () => {
    api.getBlock.mockResolvedValueOnce(block({ pending_edit: { edit_id: 'e1', diff: DIFF } }));
    api.getBlock.mockResolvedValue(block()); // the re-read: nothing is waiting any more
    api.commitEdit.mockRejectedValue(new ApiError(409, 'That change is no longer waiting.'));
    renderWithQuery(<RightPane />);
    fireEvent.click(await screen.findByRole('button', { name: /Accept Change/ }));

    await waitFor(() => expect(screen.queryByText('Proposed Change')).not.toBeInTheDocument());
    expect(screen.getByRole('alert')).toHaveTextContent(/no longer waiting/);
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
