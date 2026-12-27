import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { ApiError, listReminders } from '../api/client';
import type { Reminder, ReminderStatus } from '../api/types';
import { EmptyState, ErrorBanner, Loading } from '../components/Feedback';
import { formatIstDateTime } from '../lib/datetime';

const STATUSES: ReminderStatus[] = ['failed', 'pending', 'claimed', 'sent', 'cancelled'];

function isReminderStatus(value: string | null): value is ReminderStatus {
  return value !== null && (STATUSES as string[]).includes(value);
}

export function AdminRemindersPage(): JSX.Element {
  const [searchParams, setSearchParams] = useSearchParams();
  const requested = searchParams.get('status');
  // Defaults to failures, which keeps ?status=failed working verbatim and is
  // the only list an admin has a reason to open unprompted.
  const status: ReminderStatus = isReminderStatus(requested) ? requested : 'failed';

  const [reminders, setReminders] = useState<Reminder[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    setReminders(null);
    try {
      setReminders(await listReminders(status));
    } catch (caught) {
      setError(
        caught instanceof ApiError ? caught.message : 'Could not load reminders. Try again.',
      );
    }
  }, [status]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <main className="page">
      <h1>Reminder delivery</h1>
      <p className="page__lede">
        Failed reminders are listed first. A reminder is marked failed after three unsuccessful
        sends at 1, 5 and 30 minute intervals.
      </p>

      <div className="admin-list__header">
        <label htmlFor="status-filter">
          Status
          <select
            id="status-filter"
            value={status}
            onChange={(event) => setSearchParams({ status: event.target.value })}
          >
            {STATUSES.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="button button--secondary" onClick={() => void load()}>
          Refresh
        </button>
      </div>

      {error ? <ErrorBanner message={error} onRetry={() => void load()} /> : null}
      {reminders === null && error === null ? <Loading label="Loading reminders…" /> : null}

      {reminders !== null && reminders.length === 0 ? (
        <EmptyState>
          <p>
            {status === 'failed'
              ? 'No failed reminders. Every message has been delivered or is still queued.'
              : `No reminders with status "${status}".`}
          </p>
        </EmptyState>
      ) : null}

      {reminders !== null && reminders.length > 0 ? (
        <table className="table">
          <thead>
            <tr>
              <th>Student</th>
              <th>Deadline</th>
              <th>Offset</th>
              <th>Attempts</th>
              <th>Last attempt (IST)</th>
              <th>Error</th>
            </tr>
          </thead>
          <tbody>
            {reminders.map((reminder) => (
              <tr key={reminder.id}>
                <td>
                  {reminder.student_name}
                  <br />
                  <a href={`mailto:${reminder.student_email}`}>{reminder.student_email}</a>
                </td>
                <td>{reminder.deadline_title}</td>
                <td>{reminder.days_before} days before</td>
                <td>
                  {reminder.attempts} claim{reminder.attempts === 1 ? '' : 's'},{' '}
                  {reminder.failure_count} failure{reminder.failure_count === 1 ? '' : 's'}
                </td>
                <td>
                  {reminder.last_attempted_at === null
                    ? 'never attempted'
                    : formatIstDateTime(reminder.last_attempted_at)}
                </td>
                <td className="table__error">{reminder.last_error ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </main>
  );
}
