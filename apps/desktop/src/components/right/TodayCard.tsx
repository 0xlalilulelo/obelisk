import { describeError } from '@obelisk/api-client';
import type { CyclePlan, PrescribedSession } from '@obelisk/types';

import { ErrorNotice } from '@/components/ui/ErrorNotice';
import { exerciseSummary } from '@/lib/plan';
import { useBlock, useTodaySession } from '@/lib/queries';

const METRICS = [
  { label: 'Morning Bodyweight', value: '—' },
  { label: 'Sleep Quality', value: '—' },
  { label: 'HRV Readiness', value: '—' },
];

export function TodayCard({ blockId }: { blockId: string | null }) {
  const { data: block } = useBlock(blockId);
  const { data: session, error, refetch } = useTodaySession(blockId);
  const plan = block?.plan_json as CyclePlan | null | undefined;
  const totalWeeks = (plan?.waves.length ?? 0) * 4;

  return (
    <div className="flex flex-col gap-6 p-5">
      <section>
        <p className="label-caps mb-2">Today&apos;s session</p>
        {error && session === undefined ? (
          <ErrorNotice
            message={`Couldn't load today's session. ${describeError(error)}`}
            onAction={() => void refetch()}
          />
        ) : blockId && session === undefined ? (
          <p className="text-body-sm text-foreground-muted">Loading today&apos;s session…</p>
        ) : (
          <TodaySession session={session ?? null} totalWeeks={totalWeeks} />
        )}
      </section>

      <section>
        <p className="label-caps mb-2">Recent metrics</p>
        <div className="space-y-2">
          {METRICS.map((m) => (
            <div
              key={m.label}
              className="flex items-center justify-between rounded border border-border-subtle bg-background px-3 py-2"
            >
              <span className="text-body-sm text-foreground-muted">{m.label}</span>
              <span className="font-mono text-body-sm">{m.value}</span>
            </div>
          ))}
        </div>
        <p className="mt-2 text-body-sm text-foreground-muted/70">
          Wearable data lands in Phase 2.
        </p>
      </section>

      {plan && (
        <section>
          <p className="label-caps mb-2">Coach notes</p>
          <div className="rounded border border-border-subtle bg-background p-3 text-body-sm text-foreground-muted">
            {plan.nutrition.notes?.[0] ?? plan.subtitle ?? 'Stay consistent this week.'}
          </div>
        </section>
      )}
    </div>
  );
}

function TodaySession({
  session,
  totalWeeks,
}: {
  session: PrescribedSession | null;
  totalWeeks: number;
}) {
  if (!session) {
    return <p className="text-body-sm text-foreground-muted">No active session.</p>;
  }
  if (totalWeeks > 0 && session.global_week > totalWeeks) {
    return (
      <p className="text-body-sm text-foreground-muted">
        This Block&apos;s {totalWeeks}-week plan is complete. Ask the Coach what comes next.
      </p>
    );
  }
  const resting = session.is_rest_day || /^rest/i.test(session.session_title);
  return (
    <div className="rounded-lg border border-border-subtle bg-background p-4">
      <p className="font-mono text-body-sm text-foreground-muted">
        {session.day} · week {session.global_week}
      </p>
      <p className="mt-1 text-body-base font-semibold">
        {resting ? 'Rest day' : session.session_title}
      </p>
      <ul className="mt-3 space-y-2 text-body-sm">
        {session.exercises.map((exercise, i) => (
          <li key={`${exercise.label}-${i}`}>
            <p className="text-foreground">{exercise.label}</p>
            <p className="line-clamp-2 text-foreground-muted">{exerciseSummary(exercise)}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}
