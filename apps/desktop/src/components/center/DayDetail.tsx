import type { PlanWeekDay, PrescribedExercise } from '@obelisk/types';

import { formatReps, formatWeight } from '@/lib/plan';

/** One day of the plan: every exercise with its sets, reps and weights. */
export function DayDetail({ day }: { day: PlanWeekDay }) {
  return (
    <section className="rounded-lg border border-border-subtle bg-surface p-5">
      <h3 className="text-body-base font-semibold">{day.session_title}</h3>
      <p className="mt-0.5 font-mono text-body-sm text-foreground-muted">{day.day}</p>
      <div className="mt-4 space-y-5">
        {day.exercises.map((exercise, i) => (
          <ExerciseDetail key={`${exercise.label}-${i}`} exercise={exercise} />
        ))}
      </div>
    </section>
  );
}

function ExerciseDetail({ exercise }: { exercise: PrescribedExercise }) {
  if (exercise.sets.length === 0) {
    return (
      <div>
        <p className="text-body-base font-medium">{exercise.label}</p>
        {exercise.note && (
          <p className="mt-1 whitespace-pre-wrap text-body-base text-foreground-muted">
            {exercise.note}
          </p>
        )}
      </div>
    );
  }
  return (
    <div>
      <p className="text-body-base font-medium">{exercise.label}</p>
      <table className="mt-2 w-full text-body-base">
        <thead>
          <tr className="label-caps border-b border-border-subtle text-left">
            <th className="w-16 pb-1.5 font-semibold">Set</th>
            <th className="w-20 pb-1.5 font-semibold">Reps</th>
            <th className="pb-1.5 font-semibold">Weight</th>
            <th className="pb-1.5 text-right font-semibold">% of training max</th>
          </tr>
        </thead>
        <tbody className="font-mono">
          {exercise.sets.map((set) => (
            <tr key={set.set_index} className="border-b border-border-subtle/50">
              <td className="py-1.5 text-foreground-muted">{set.set_index}</td>
              <td className="py-1.5">{formatReps(set)}</td>
              <td className="py-1.5">{formatWeight(set.weight_lb)}</td>
              <td className="py-1.5 text-right text-foreground-muted">
                {Math.round(set.pct * 100)}%
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {exercise.sets.some((set) => set.amrap) && (
        <p className="mt-1.5 text-body-sm text-foreground-muted">
          “+” means as many good reps as you can, stopping 1–2 short of failure.
        </p>
      )}
    </div>
  );
}
