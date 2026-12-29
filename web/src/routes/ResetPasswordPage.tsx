import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import { ApiError, confirmPasswordReset } from '../api/client';
import { ErrorBanner, SuccessBanner } from '../components/Feedback';
import { PasswordField } from '../components/PasswordField';

/** Mirrors the server's bounds so the form can answer without a round trip.
 *  The server remains the authority. */
const PASSWORD_MIN_CHARS = 10;
const PASSWORD_MAX_BYTES = 72;

export function validateNewPassword(password: string, confirmation: string): string | undefined {
  if (password.length < PASSWORD_MIN_CHARS) {
    return `Use at least ${PASSWORD_MIN_CHARS} characters.`;
  }
  if (new TextEncoder().encode(password).length > PASSWORD_MAX_BYTES) {
    // Measured in bytes: accented and non-Latin letters take more than one
    // byte each, and bcrypt ignores anything past 72.
    return `Too long: ${PASSWORD_MAX_BYTES} bytes maximum.`;
  }
  if (confirmation !== password) {
    return 'The two passwords do not match.';
  }
  return undefined;
}

/**
 * Sets a new password from an emailed reset link.
 *
 * On success this routes to the sign-in page rather than establishing a session:
 * a reset link arrives by email, and email is forwarded, shared and left open on
 * shared machines, so possession of the link must not be possession of the
 * session.
 */
export function ResetPasswordPage(): JSX.Element {
  const { token } = useParams<{ token: string }>();
  const navigate = useNavigate();

  const [password, setPassword] = useState('');
  const [confirmation, setConfirmation] = useState('');
  const [fieldError, setFieldError] = useState<string | undefined>();
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [done, setDone] = useState(false);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setFormError(null);

    const problem = validateNewPassword(password, confirmation);
    setFieldError(problem);
    if (problem !== undefined) {
      return;
    }

    if (token === undefined || token === '') {
      setFormError('This password reset link is incomplete. Request a new one.');
      return;
    }

    setSubmitting(true);
    try {
      await confirmPasswordReset(token, password);
      setDone(true);
    } catch (error) {
      if (error instanceof ApiError) {
        setFormError(error.message);
      } else {
        setFormError('Could not reach the server. Check your connection and try again.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  if (done) {
    return (
      <main className="page page--narrow">
        <h1>Password changed</h1>
        <SuccessBanner message="Your password has been changed. Sign in with it to continue." />
        <p>
          <button
            type="button"
            className="button"
            onClick={() => navigate('/login', { replace: true })}
          >
            Go to sign in
          </button>
        </p>
      </main>
    );
  }

  return (
    <main className="page page--narrow">
      <h1>Set a new password</h1>
      <p className="page__lede">
        Choose a password of at least {PASSWORD_MIN_CHARS} characters. You will sign in with it
        afterwards.
      </p>

      {formError ? <ErrorBanner message={formError} /> : null}

      <form onSubmit={handleSubmit} noValidate>
        <PasswordField
          id="password"
          label="New password"
          value={password}
          onChange={setPassword}
          error={fieldError}
          hint={`At least ${PASSWORD_MIN_CHARS} characters.`}
          autoComplete="new-password"
        />

        <PasswordField
          id="confirmation"
          label="Confirm new password"
          value={confirmation}
          onChange={setConfirmation}
          autoComplete="new-password"
        />

        <button type="submit" className="button" disabled={submitting}>
          {submitting ? 'Saving…' : 'Set new password'}
        </button>
      </form>

      <p className="page__footnote">
        Links expire one hour after they are sent.{' '}
        <Link to="/forgot-password">Request a new one</Link> if yours has lapsed.
      </p>
    </main>
  );
}
