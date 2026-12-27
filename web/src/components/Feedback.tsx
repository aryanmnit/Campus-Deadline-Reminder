/** Shared loading, error and empty states. Every networked page uses these;
 *  nothing fails silently. */

import type { ReactNode } from 'react';

export function Loading({ label = 'Loading…' }: { label?: string }): JSX.Element {
  return (
    <p className="feedback feedback--loading" role="status" aria-live="polite">
      {label}
    </p>
  );
}

export function ErrorBanner({
  message,
  onRetry,
}: {
  message: string;
  onRetry?: () => void;
}): JSX.Element {
  return (
    <div className="feedback feedback--error" role="alert">
      <p>{message}</p>
      {onRetry ? (
        <button type="button" onClick={onRetry} className="button button--secondary">
          Try again
        </button>
      ) : null}
    </div>
  );
}

export function EmptyState({ children }: { children: ReactNode }): JSX.Element {
  return <div className="feedback feedback--empty">{children}</div>;
}

export function SuccessBanner({ message }: { message: string }): JSX.Element {
  return (
    <div className="feedback feedback--success" role="status">
      <p>{message}</p>
    </div>
  );
}
