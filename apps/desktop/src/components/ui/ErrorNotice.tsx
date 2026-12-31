import { AlertTriangle } from 'lucide-react';

import { cn } from '@/lib/utils';

interface ErrorNoticeProps {
  message: string;
  /** Label + handler for the main way out (usually "Try again"). */
  actionLabel?: string;
  onAction?: () => void;
  onDismiss?: () => void;
  className?: string;
}

/** A visible, plain-language failure message. Failures are never silent. */
export function ErrorNotice({
  message,
  actionLabel = 'Try again',
  onAction,
  onDismiss,
  className,
}: ErrorNoticeProps) {
  return (
    <div
      role="alert"
      className={cn(
        'flex items-start gap-3 rounded border border-error/40 bg-error/5 px-3 py-2.5 text-body-sm',
        className,
      )}
    >
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-error" strokeWidth={1.5} />
      <p className="min-w-0 flex-1 text-foreground">{message}</p>
      {onAction && (
        <button
          onClick={onAction}
          className="shrink-0 font-medium text-primary-accent hover:underline"
        >
          {actionLabel}
        </button>
      )}
      {onDismiss && (
        <button
          onClick={onDismiss}
          className="shrink-0 text-foreground-muted hover:text-foreground"
        >
          Dismiss
        </button>
      )}
    </div>
  );
}
