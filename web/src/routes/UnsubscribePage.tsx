import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';

import { ApiError, unsubscribe } from '../api/client';
import { ErrorBanner, SuccessBanner } from '../components/Feedback';

type Stage =
  | { kind: 'confirm' }
  | { kind: 'working' }
  | { kind: 'done'; message: string }
  | { kind: 'failed'; message: string };

/**
 * Landing page for the unsubscribe link in every reminder email.
 *
 * It asks before acting rather than unsubscribing on load: mail clients and
 * link scanners prefetch URLs, and a prefetch must not silently stop someone's
 * reminders. The underlying endpoint is idempotent either way.
 */
export function UnsubscribePage(): JSX.Element {
  const { token } = useParams<{ token: string }>();
  const [stage, setStage] = useState<Stage>({ kind: 'confirm' });

  const handleConfirm = async (): Promise<void> => {
    if (token === undefined || token === '') {
      setStage({ kind: 'failed', message: 'This unsubscribe link is incomplete.' });
      return;
    }
    setStage({ kind: 'working' });
    try {
      const response = await unsubscribe(token);
      setStage({ kind: 'done', message: response.message });
    } catch (error) {
      setStage({
        kind: 'failed',
        message:
          error instanceof ApiError
            ? error.message
            : 'Could not reach the server. Check your connection and try again.',
      });
    }
  };

  return (
    <main className="page page--narrow">
      <h1>Stop reminder emails</h1>

      {stage.kind === 'confirm' || stage.kind === 'working' ? (
        <>
          <p>
            Confirm below and we will stop sending deadline reminders to this address, including any
            already queued for tonight.
          </p>
          <p className="page__footnote">
            You can turn them back on at any time from your deadlines page.
          </p>
          <button
            type="button"
            className="button button--danger"
            onClick={handleConfirm}
            disabled={stage.kind === 'working'}
          >
            {stage.kind === 'working' ? 'Unsubscribing…' : 'Yes, stop reminder emails'}
          </button>
        </>
      ) : null}

      {stage.kind === 'done' ? (
        <>
          <SuccessBanner message={stage.message} />
          <p>
            Changed your mind? <Link to="/login">Sign in</Link> and turn reminders back on from your
            deadlines page.
          </p>
        </>
      ) : null}

      {stage.kind === 'failed' ? (
        <>
          <ErrorBanner message={stage.message} />
          <p className="page__footnote">
            If you copied the link by hand, some of it may be missing. Open it from the email
            instead.
          </p>
        </>
      ) : null}
    </main>
  );
}
