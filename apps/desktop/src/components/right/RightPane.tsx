import { describeError } from '@obelisk/api-client';
import { useState } from 'react';

import { ErrorNotice } from '@/components/ui/ErrorNotice';
import { useBlock } from '@/lib/queries';
import { useAppStore } from '@/lib/store';

import { DiffViewer } from './DiffViewer';
import { TodayCard } from './TodayCard';

interface GateNotice {
  blockId: string;
  message: string;
}

export function RightPane() {
  const activeBlockId = useAppStore((s) => s.activeBlockId);
  // The staged change lives on the server, so it survives a reload, a second
  // device, and being approved or declined in chat instead of with the buttons.
  const { data: block } = useBlock(activeBlockId);
  const pending = block?.pending_edit;
  // Held here, not in the approval panel: when a change turns out to be resolved
  // already, the panel closes — and the athlete still needs to know their click did nothing.
  const [notice, setNotice] = useState<GateNotice | null>(null);

  function reportFailure(blockId: string, error: unknown) {
    setNotice({ blockId, message: `That didn't go through. ${describeError(error)}` });
  }

  return (
    <aside className="min-h-0 overflow-y-auto border-l border-border-subtle bg-surface">
      {notice && notice.blockId === activeBlockId && (
        <div className="px-5 pt-4">
          <ErrorNotice message={notice.message} onDismiss={() => setNotice(null)} />
        </div>
      )}
      {pending && activeBlockId ? (
        <DiffViewer
          key={pending.edit_id}
          blockId={activeBlockId}
          edit={{ editId: pending.edit_id, diff: pending.diff }}
          onAttempt={() => setNotice(null)}
          onFailure={(error) => reportFailure(activeBlockId, error)}
        />
      ) : (
        <TodayCard blockId={activeBlockId} />
      )}
    </aside>
  );
}
