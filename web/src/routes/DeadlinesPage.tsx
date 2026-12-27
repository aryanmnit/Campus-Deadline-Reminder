import { useCallback, useEffect, useState } from 'react';

import { ApiError, listDeadlines, setSubscription, UnauthorizedError } from '../api/client';
import type { Deadline } from '../api/types';
import { EmptyState, ErrorBanner, Loading } from '../components/Feedback';
import {
  describeDaysRemaining,
  daysRemaining,
  formatIstDateTime,
  formatIstWeekday,
} from '../lib/datetime';
import { useSession } from '../session';

function urgencyClass(days: number): string {
  if (days <= 1) return 'deadline deadline--urgent';
  if (days <= 7) return 'deadline deadline--soon';
  return 'deadline';
}

function DeadlineCard({ deadline }: { deadline: Deadline }): JSX.Element {
  const days = daysRemaining(deadline.due_at);
  return (
    <li className={urgencyClass(days)}>
      <div className="deadline__head">
        <h2>{deadline.title}</h2>
        <span className="deadline__countdown">{describeDaysRemaining(deadline.due_at)}</span>
      </div>
      <p className="deadline__when">
        <time dateTime={deadline.due_at}>
          {formatIstWeekday(deadline.due_at)}, {formatIstDateTime(deadline.due_at)} IST
        </time>
      </p>
      {deadline.description ? <p className="deadline__body">{deadline.description}</p> : null}
    </li>
  );
}

export function DeadlinesPage(): JSX.Element {
  const { user, patchUser } = useSession();
  const [deadlines, setDeadlines] = useState<Deadline[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [subscriptionBusy, setSubscriptionBusy] = useState(false);
  const [subscriptionError, setSubscriptionError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    setDeadlines(null);
    try {
      setDeadlines(await listDeadlines());
    } catch (caught) {
      if (caught instanceof UnauthorizedError) {
        // The guard handles the redirect; nothing useful to show here.
        return;
      }
      setError(
        caught instanceof ApiError
          ? caught.message
          : 'Could not load your deadlines. Check your connection and try again.',
      );
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleSubscription = async (): Promise<void> => {
    if (!user) return;
    const next = !user.subscribed;
    setSubscriptionBusy(true);
    setSubscriptionError(null);
    try {
      await setSubscription(next);
      patchUser({ subscribed: next });
      if (next) {
        // Re-subscribing backfills reminders, so the list may have changed.
        await load();
      }
    } catch (caught) {
      setSubscriptionError(
        caught instanceof ApiError ? caught.message : 'Could not update your preference.',
      );
    } finally {
      setSubscriptionBusy(false);
    }
  };

  const pastFinalYear = user?.study_year !== null && (user?.study_year ?? 0) > 4;

  return (
    <main className="page">
      <h1>Your upcoming deadlines</h1>
      {user?.branch ? (
        <p className="page__lede">
          {user.branch}
          {user.study_year !== null ? `, year ${user.study_year}` : ''} · times shown in IST
        </p>
      ) : null}

      <div className="subscription">
        <p>
          {user?.subscribed
            ? 'Reminder emails are on.'
            : 'Reminder emails are off. You will still see deadlines here.'}
        </p>
        <button
          type="button"
          className="button button--secondary"
          onClick={toggleSubscription}
          disabled={subscriptionBusy}
        >
          {subscriptionBusy
            ? 'Saving…'
            : user?.subscribed
              ? 'Turn off reminder emails'
              : 'Turn reminder emails back on'}
        </button>
      </div>
      {subscriptionError ? <ErrorBanner message={subscriptionError} /> : null}

      {error ? <ErrorBanner message={error} onRetry={() => void load()} /> : null}
      {deadlines === null && error === null ? <Loading label="Loading your deadlines…" /> : null}

      {deadlines !== null && deadlines.length === 0 ? (
        pastFinalYear ? (
          <EmptyState>
            <p>
              Your batch has finished its fourth year, so no cohort matches your account any more.
              Deadlines are targeted at years 1 to 4.
            </p>
          </EmptyState>
        ) : (
          <EmptyState>
            <p>No upcoming deadlines for your branch and year. We will email you when one is added.</p>
          </EmptyState>
        )
      ) : null}

      {deadlines !== null && deadlines.length > 0 ? (
        <ul className="deadline-list">
          {deadlines.map((deadline) => (
            <DeadlineCard key={deadline.id} deadline={deadline} />
          ))}
        </ul>
      ) : null}
    </main>
  );
}
