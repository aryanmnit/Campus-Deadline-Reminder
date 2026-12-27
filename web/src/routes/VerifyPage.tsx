import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';

import { ApiError, verifyEmail } from '../api/client';
import { ErrorBanner, Loading, SuccessBanner } from '../components/Feedback';

type Outcome =
  | { kind: 'pending' }
  | { kind: 'confirmed'; message: string }
  | { kind: 'rejected'; message: string };

/**
 * Landing page for the link in a verification email.
 *
 * The token is in the URL, so this route calls the API on mount and reports
 * what happened. Mail clients prefetch links, so the request is fired exactly
 * once per mount even under React 18 StrictMode's double-invoked effects.
 */
export function VerifyPage(): JSX.Element {
  const { token } = useParams<{ token: string }>();
  const [outcome, setOutcome] = useState<Outcome>({ kind: 'pending' });
  const requested = useRef(false);

  useEffect(() => {
    if (requested.current) {
      return;
    }
    requested.current = true;

    const run = async (): Promise<void> => {
      if (token === undefined || token === '') {
        setOutcome({ kind: 'rejected', message: 'This confirmation link is incomplete.' });
        return;
      }
      try {
        const response = await verifyEmail(token);
        setOutcome({ kind: 'confirmed', message: response.message });
      } catch (error) {
        setOutcome({
          kind: 'rejected',
          message:
            error instanceof ApiError
              ? error.message
              : 'Could not reach the server. Check your connection and open the link again.',
        });
      }
    };

    void run();
  }, [token]);

  return (
    <main className="page page--narrow">
      <h1>Confirm your email address</h1>

      {outcome.kind === 'pending' ? <Loading label="Confirming your address…" /> : null}

      {outcome.kind === 'confirmed' ? (
        <>
          <SuccessBanner message={outcome.message} />
          <p>
            Reminders for your branch and year are queued, including any deadline added while you
            were confirming.
          </p>
          <p>
            <Link to="/login" className="button">
              Sign in
            </Link>
          </p>
        </>
      ) : null}

      {outcome.kind === 'rejected' ? (
        <>
          <ErrorBanner message={outcome.message} />
          <p className="page__footnote">
            Confirmation links expire after 24 hours. Signing up again with the same address sends a
            fresh one, and creates no second account.
          </p>
          <p>
            <Link to="/signup">Back to sign up</Link>
          </p>
        </>
      ) : null}
    </main>
  );
}
