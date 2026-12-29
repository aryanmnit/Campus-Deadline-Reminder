import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link } from 'react-router-dom';

import { ApiError, requestPasswordReset } from '../api/client';
import { ErrorBanner, SuccessBanner } from '../components/Feedback';
import { Field, fieldAria } from '../components/Field';

/**
 * Requests a password reset link.
 *
 * The confirmation is identical whether or not the address is registered. The
 * API answers the same way for the same reason: this page must not become a way
 * to discover who has an account.
 */
export function ForgotPasswordPage(): JSX.Element {
  const [email, setEmail] = useState('');
  const [fieldError, setFieldError] = useState<string | undefined>();
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [sent, setSent] = useState(false);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setFormError(null);
    setFieldError(undefined);

    const trimmed = email.trim();
    if (trimmed === '') {
      setFieldError('Enter your email address.');
      return;
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(trimmed)) {
      setFieldError('Enter a valid email address.');
      return;
    }

    setSubmitting(true);
    try {
      await requestPasswordReset(trimmed);
      setSent(true);
    } catch (error) {
      if (error instanceof ApiError && error.status === 429) {
        setFormError(error.message);
      } else if (error instanceof ApiError) {
        setFormError(error.message);
      } else {
        setFormError('Could not reach the server. Check your connection and try again.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  if (sent) {
    return (
      <main className="page page--narrow">
        <h1>Check your inbox</h1>
        <SuccessBanner message="If that address is registered, a password reset link is on its way." />
        <p>
          The link expires in one hour and can be used once. If it does not arrive, check your
          spam folder before requesting another.
        </p>
        <p>
          <Link to="/login">Back to sign in</Link>
        </p>
      </main>
    );
  }

  return (
    <main className="page page--narrow">
      <h1>Forgot your password?</h1>
      <p className="page__lede">
        Enter the address you signed up with and we will email you a link to set a new password.
      </p>

      {formError ? <ErrorBanner message={formError} /> : null}

      <form onSubmit={handleSubmit} noValidate>
        <Field id="email" label="Email address" error={fieldError}>
          <input
            {...fieldAria('email', fieldError)}
            type="email"
            value={email}
            autoComplete="email"
            onChange={(event) => setEmail(event.target.value)}
          />
        </Field>

        <button type="submit" className="button" disabled={submitting}>
          {submitting ? 'Sending…' : 'Email me a reset link'}
        </button>
      </form>

      <p className="page__footnote">
        Remembered it? <Link to="/login">Sign in</Link>.
      </p>
    </main>
  );
}
