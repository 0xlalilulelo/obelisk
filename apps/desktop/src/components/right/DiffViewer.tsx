import { Check, Columns2, GitCompareArrows, Loader2, Rows3, X } from 'lucide-react';
import { useState } from 'react';

import { Button } from '@/components/ui/button';
import { diffSummary, parseDiff, type PendingEdit } from '@/lib/diff';
import { useCommitEdit, useRejectEdit } from '@/lib/queries';
import { cn } from '@/lib/utils';

type DiffView = 'unified' | 'split';

interface DiffViewerProps {
  blockId: string;
  edit: PendingEdit;
  /** The athlete pressed Accept or Reject. */
  onAttempt: () => void;
  /** That request failed; shown by the parent, which outlives this panel. */
  onFailure: (error: unknown) => void;
}

export function DiffViewer({ blockId, edit, onAttempt, onFailure }: DiffViewerProps) {
  const commit = useCommitEdit(blockId, onFailure);
  const reject = useRejectEdit(blockId, onFailure);
  const [view, setView] = useState<DiffView>('unified');

  const rows = parseDiff(edit.diff);
  const summary = diffSummary(edit.diff);
  const busy = commit.isPending || reject.isPending;

  // The panel closes by itself once the server reports no pending change; after a
  // failure it stays open with the buttons still usable.
  function onAccept() {
    onAttempt();
    commit.mutate(edit.editId);
  }
  function onReject() {
    onAttempt();
    reject.mutate(edit.editId);
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-border-subtle px-5 py-4">
        <div className="flex items-center gap-2">
          <span className="h-2 w-2 rounded-full bg-copper" />
          <span className="label-caps">Proposed Change</span>
        </div>
        {rows.length > 0 && (
          <div className="flex rounded border border-border-subtle p-0.5">
            <ViewButton active={view === 'unified'} onClick={() => setView('unified')} icon={Rows3}>
              Unified
            </ViewButton>
            <ViewButton active={view === 'split'} onClick={() => setView('split')} icon={Columns2}>
              Split
            </ViewButton>
          </div>
        )}
      </div>

      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-5">
        {/* Rationale — the coach's one-line summary of why the plan changed. */}
        <div className="rounded border border-border-subtle bg-surface-elevated/40 px-3 py-2.5">
          <div className="flex items-center gap-2 text-body-base">
            <GitCompareArrows className="h-4 w-4 text-foreground-muted" strokeWidth={1.5} />
            <span>{summary || 'Plan edit'}</span>
          </div>
        </div>

        {rows.length === 0 ? (
          <pre className="whitespace-pre-wrap rounded border border-border-subtle bg-background p-3 font-mono text-body-sm text-foreground-muted">
            {edit.diff}
          </pre>
        ) : view === 'unified' ? (
          rows.map((r, i) => (
            <div key={i} className="space-y-1.5">
              <p className="font-mono text-body-sm text-foreground-muted">{r.path}</p>
              <div className="rounded border border-error/30 bg-error/5 px-3 py-2">
                <p className="label-caps text-error">Current</p>
                <p className="font-mono text-body-sm line-through">{r.before || '—'}</p>
              </div>
              <div className="rounded border border-primary-accent/40 bg-primary/10 px-3 py-2">
                <p className="label-caps text-primary-accent">Proposed</p>
                <p className="font-mono text-body-sm">{r.after || '—'}</p>
              </div>
            </div>
          ))
        ) : (
          rows.map((r, i) => (
            <div key={i} className="space-y-1.5">
              <p className="font-mono text-body-sm text-foreground-muted">{r.path}</p>
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded border border-error/30 bg-error/5 px-3 py-2">
                  <p className="label-caps text-error">Current</p>
                  <p className="font-mono text-body-sm line-through">{r.before || '—'}</p>
                </div>
                <div className="rounded border border-primary-accent/40 bg-primary/10 px-3 py-2">
                  <p className="label-caps text-primary-accent">Proposed</p>
                  <p className="font-mono text-body-sm">{r.after || '—'}</p>
                </div>
              </div>
            </div>
          ))
        )}
      </div>

      <div className="space-y-2 border-t border-border-subtle p-4">
        <p className="text-body-sm text-foreground-muted">
          Your plan stays as it is until you accept.
        </p>
        <Button className="w-full" onClick={onAccept} disabled={busy}>
          {commit.isPending ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Check className="h-4 w-4" strokeWidth={1.5} />
          )}
          Accept Change
        </Button>
        <Button variant="secondary" className="w-full" onClick={onReject} disabled={busy}>
          <X className="h-4 w-4" strokeWidth={1.5} />
          Reject
        </Button>
      </div>
    </div>
  );
}

function ViewButton({
  active,
  onClick,
  icon: Icon,
  children,
}: {
  active: boolean;
  onClick: () => void;
  icon: typeof Rows3;
  children: React.ReactNode;
}) {
  return (
    <button
      onClick={onClick}
      className={cn(
        'flex items-center gap-1.5 rounded px-2.5 py-1 text-body-sm transition-colors',
        active ? 'bg-surface-elevated text-foreground' : 'text-foreground-muted',
      )}
    >
      <Icon className="h-3.5 w-3.5" strokeWidth={1.5} />
      {children}
    </button>
  );
}
