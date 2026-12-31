import type { PrescribedExercise, PrescribedSet } from '@obelisk/types';

const MS_PER_DAY = 86_400_000;

/** Today's calendar date in the user's own timezone, as YYYY-MM-DD. */
export function localIsoDate(now: Date = new Date()): string {
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${month}-${day}`;
}

/** Monday-first weekday index (Mon = 0 … Sun = 6), matching the plan's day order. */
export function weekdayIndex(now: Date = new Date()): number {
  return (now.getDay() + 6) % 7;
}

/**
 * The plan week (1-based) that `now` falls in, clamped to the plan's length.
 * Weeks are aligned to the Block's start date, the same way the server counts them.
 */
export function currentWeek(
  startDate: string | null | undefined,
  totalWeeks: number,
  now: Date = new Date(),
): number {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(startDate ?? '');
  if (!match || totalWeeks < 1) return 1;
  const start = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  const week = Math.floor((today - start) / MS_PER_DAY / 7) + 1;
  return Math.min(Math.max(week, 1), totalWeeks);
}

export function formatWeight(weightLb: number | null): string {
  return weightLb === null ? 'by feel' : `${weightLb} lb`;
}

/** "5+" marks a set taken for as many good reps as possible. */
export function formatReps(set: PrescribedSet): string {
  return set.amrap ? `${set.reps}+` : String(set.reps);
}

/** One line for compact views, e.g. "3 sets · top set 5+ × 240 lb". */
export function exerciseSummary(exercise: PrescribedExercise): string {
  const top = exercise.sets[exercise.sets.length - 1];
  if (!top) return exercise.note ?? '';
  const count = `${exercise.sets.length} set${exercise.sets.length === 1 ? '' : 's'}`;
  return `${count} · top set ${formatReps(top)} × ${formatWeight(top.weight_lb)}`;
}
