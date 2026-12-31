import { describeError } from '@obelisk/api-client';
import type { CyclePlan, PlanWeekDay } from '@obelisk/types';
import { Loader2 } from 'lucide-react';
import { useEffect, useState } from 'react';

import { ErrorNotice } from '@/components/ui/ErrorNotice';
import { currentWeek, weekdayIndex } from '@/lib/plan';
import { useBlock, useWeek } from '@/lib/queries';
import { cn } from '@/lib/utils';

import { DayDetail } from './DayDetail';

export function PlanTab({ blockId }: { blockId: string }) {
  const { data: block, isLoading, error, refetch } = useBlock(blockId);
  const plan = block?.plan_json as CyclePlan | null | undefined;
  const totalWeeks = Math.max((plan?.waves.length ?? 0) * 4, 1);
  const thisWeek = currentWeek(block?.start_date, totalWeeks);

  const [week, setWeek] = useState(thisWeek);
  const [selectedDay, setSelectedDay] = useState(weekdayIndex());
  // Open on the week the athlete is actually in once the Block has loaded.
  useEffect(() => setWeek(thisWeek), [blockId, thisWeek]);

  if (isLoading) return <Spinner />;
  if (error && !block) {
    return (
      <div className="p-6">
        <ErrorNotice
          message={`Couldn't load this Block. ${describeError(error)}`}
          onAction={() => void refetch()}
        />
      </div>
    );
  }
  if (!plan) {
    return (
      <div className="p-8 text-body-base text-foreground-muted">
        This Block has no plan yet. Ask the Coach to draft one.
      </div>
    );
  }

  const activeWave = Math.floor((week - 1) / 4);
  return (
    <div className="flex flex-col gap-6 p-6">
      {/* Block header + wave progress */}
      <section className="rounded-lg border border-border-subtle bg-surface p-5">
        <div className="flex items-baseline justify-between">
          <h2 className="text-headline-md font-semibold">{plan.title}</h2>
          <span className="font-mono text-body-sm text-foreground-muted">
            {totalWeeks} wks · {plan.program_model.replace('_', ' ')}
          </span>
        </div>
        <div className="mt-4 flex gap-2">
          {plan.waves.map((w, i) => (
            <button
              key={w.wave_num}
              className="flex-1 text-left"
              onClick={() => setWeek(i * 4 + 1)}
            >
              <div
                className={cn(
                  'h-1 rounded-full',
                  i === activeWave ? 'bg-primary-accent' : 'bg-border-subtle',
                )}
              />
              <p className="mt-2 text-body-sm text-foreground-muted">
                Wave {w.wave_num}: {w.phase ?? 'strength'}{' '}
                <span className="font-mono">({w.week_range})</span>
              </p>
            </button>
          ))}
        </div>
      </section>

      <WeekPicker week={week} totalWeeks={totalWeeks} thisWeek={thisWeek} onChange={setWeek} />
      <WeekView
        blockId={blockId}
        week={week}
        selectedDay={selectedDay}
        onSelectDay={setSelectedDay}
      />

      {/* Nutrition footer */}
      <section className="flex items-center justify-between rounded border border-border-subtle bg-surface px-4 py-3">
        <span className="label-caps">Target nutrition</span>
        <div className="flex items-center gap-4 font-mono text-body-sm">
          <span>P {plan.nutrition.protein_g} g</span>
          <span>
            {plan.nutrition.calories_low.toLocaleString()}–
            {plan.nutrition.calories_high.toLocaleString()} kcal
          </span>
          <span className="text-foreground-muted">MAF {plan.maf_cap_bpm} bpm</span>
        </div>
      </section>
    </div>
  );
}

function Spinner() {
  return (
    <div className="flex h-full items-center justify-center py-10 text-foreground-muted">
      <Loader2 className="h-5 w-5 animate-spin" />
    </div>
  );
}

interface WeekPickerProps {
  week: number;
  totalWeeks: number;
  thisWeek: number;
  onChange: (week: number) => void;
}

function WeekPicker({ week, totalWeeks, thisWeek, onChange }: WeekPickerProps) {
  return (
    <section>
      <p className="label-caps mb-2">Week</p>
      <div className="flex flex-wrap gap-1.5">
        {Array.from({ length: totalWeeks }, (_, i) => i + 1).map((n) => (
          <button
            key={n}
            onClick={() => onChange(n)}
            aria-label={`Week ${n}`}
            aria-pressed={n === week}
            title={n === thisWeek ? 'This week' : undefined}
            className={cn(
              'h-8 min-w-8 rounded border px-2 font-mono text-body-sm transition-colors',
              n === week
                ? 'border-primary-accent bg-surface-elevated text-foreground'
                : 'border-border-subtle bg-surface text-foreground-muted hover:bg-surface-elevated/60',
              n === thisWeek && n !== week && 'border-primary-accent/50',
            )}
          >
            {n}
          </button>
        ))}
      </div>
    </section>
  );
}

interface WeekViewProps {
  blockId: string;
  week: number;
  selectedDay: number;
  onSelectDay: (index: number) => void;
}

function WeekView({ blockId, week, selectedDay, onSelectDay }: WeekViewProps) {
  const { data, isLoading, error, refetch } = useWeek(blockId, week);
  if (isLoading) return <Spinner />;
  if (!data) {
    // No error yet means the request is on hold (offline), not that it failed.
    const reason = error ? describeError(error) : 'Waiting for a connection.';
    return (
      <ErrorNotice
        message={`Couldn't load week ${week}. ${reason}`}
        onAction={() => void refetch()}
      />
    );
  }
  const day = data.days[selectedDay] ?? data.days[0];
  const heading = [data.phase, data.label].filter(Boolean).join(' · ');
  return (
    <>
      <section>
        <p className="label-caps mb-2">
          Week {data.global_week} of {data.total_weeks}
          {heading && ` — ${heading}`}
          {data.is_deload && ' (deload)'}
        </p>
        <div className="flex gap-2 overflow-x-auto pb-1">
          {data.days.map((d, i) => (
            <button
              key={d.day}
              onClick={() => onSelectDay(i)}
              aria-pressed={d === day}
              className={cn(
                'min-w-[150px] shrink-0 rounded border p-3 text-left transition-colors',
                d === day
                  ? 'border-primary-accent bg-surface-elevated'
                  : 'border-border-subtle bg-surface hover:bg-surface-elevated/60',
              )}
            >
              <div className="flex items-center justify-between">
                <span className="font-mono text-body-sm font-medium">{d.day}</span>
                <IntensityChip day={d} />
              </div>
              <p className="mt-2 truncate text-body-sm text-foreground-muted">{d.session_title}</p>
            </button>
          ))}
        </div>
      </section>
      {day && <DayDetail day={day} />}
    </>
  );
}

function IntensityChip({ day }: { day: PlanWeekDay }) {
  const hasBarbellWork = day.exercises.some((e) => e.kind === 'main');
  const { label, cls } = day.is_rest_day
    ? { label: 'REST', cls: 'border-border-subtle text-foreground-muted' }
    : hasBarbellWork || /heavy|strength|quality|long/i.test(day.session_title)
      ? { label: 'HARD', cls: 'border-error/40 text-error' }
      : { label: 'MOD', cls: 'border-copper/40 text-copper' };
  return (
    <span className={cn('rounded-sm border px-1.5 py-0.5 text-[10px] font-semibold', cls)}>
      {label}
    </span>
  );
}
