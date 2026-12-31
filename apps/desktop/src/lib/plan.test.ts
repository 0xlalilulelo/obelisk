import type { PrescribedExercise } from '@obelisk/types';
import { describe, expect, it } from 'vitest';

import {
  currentWeek,
  exerciseSummary,
  formatReps,
  formatWeight,
  localIsoDate,
  weekdayIndex,
} from './plan';

describe('currentWeek', () => {
  const start = '2026-01-05'; // a Monday

  it.each([
    ['2026-01-05', 1],
    ['2026-01-11', 1],
    ['2026-01-12', 2],
    ['2026-03-01', 8],
  ])('on %s it is week %d', (day, week) => {
    expect(currentWeek(start, 12, new Date(`${day}T15:30:00`))).toBe(week);
  });

  it('clamps to the plan before it starts and after it ends', () => {
    expect(currentWeek(start, 12, new Date('2025-12-01T09:00:00'))).toBe(1);
    expect(currentWeek(start, 12, new Date('2027-01-01T09:00:00'))).toBe(12);
  });

  it('falls back to week 1 without a start date', () => {
    expect(currentWeek(null, 12)).toBe(1);
    expect(currentWeek('not a date', 12)).toBe(1);
  });
});

describe('date helpers', () => {
  it('formats the local calendar date and a Monday-first weekday', () => {
    const sunday = new Date(2026, 0, 4, 23, 30);
    expect(localIsoDate(sunday)).toBe('2026-01-04');
    expect(weekdayIndex(sunday)).toBe(6);
    expect(weekdayIndex(new Date(2026, 0, 5, 0, 5))).toBe(0);
  });
});

describe('set formatting', () => {
  const squat: PrescribedExercise = {
    label: 'Back Squat — main',
    kind: 'main',
    rest_default_sec: 180,
    sets: [
      { set_index: 1, pct: 0.65, reps: 5, amrap: false, weight_lb: 145 },
      { set_index: 2, pct: 0.75, reps: 5, amrap: false, weight_lb: 165 },
      { set_index: 3, pct: 0.85, reps: 5, amrap: true, weight_lb: 185 },
    ],
  };

  it('shows reps, AMRAP sets and weights', () => {
    expect(formatReps(squat.sets[0])).toBe('5');
    expect(formatReps(squat.sets[2])).toBe('5+');
    expect(formatWeight(185)).toBe('185 lb');
    expect(formatWeight(null)).toBe('by feel');
    expect(exerciseSummary(squat)).toBe('3 sets · top set 5+ × 185 lb');
  });

  it('falls back to the note for free-text work', () => {
    const carry: PrescribedExercise = {
      label: 'Loaded carry',
      kind: 'note',
      note: 'Farmer carry 2×65# — 4×40 m',
      rest_default_sec: 90,
      sets: [],
    };
    expect(exerciseSummary(carry)).toBe('Farmer carry 2×65# — 4×40 m');
  });
});
