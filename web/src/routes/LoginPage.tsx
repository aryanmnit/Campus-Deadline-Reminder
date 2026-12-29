import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import { ApiError, login } from '../api/client';
import { ErrorBanner } from '../components/Feedback';
import { Field, fieldAria } from '../components/Field';
import { PasswordField } from '../components/PasswordField';
import { useSession } from '../session';

export function LoginPage(): JSX.Element {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const [needsVerification, setNeedsVerification] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const { refresh } = useSession();
  const navigate = useNavigate();

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setFormError(null);
    setNeedsVerification(false);

    if (email.trim() === '' || password === '') {
      setFormError('Enter your email address and password.');
      return;
    }

    setSubmitting(true);
    try {
      await login({ email: email.trim(), password });
      await refresh();
      navigate('/', { replace: true });
    } catch (error) {
      if (error instanceof ApiError) {
        // 403 means the account exists but its address is unconfirmed - worth
        // saying plainly, because the fix is in the user's inbox.
        setNeedsVerification(error.status === 403);
        setFormError(error.message);
      } else {
        setFormError('Could not reach the server. Check your connection and try again.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="page page--narrow">
      <h1>Sign in</h1>

      {formError ? <ErrorBanner message={formError} /> : null}
      {needsVerification ? (
        <p className="page__footnote">
          The confirmation link expires after 24 hours. If yours has lapsed, sign up again with the
          same address to get a fresh one.
        </p>
      ) : null}

      <form onSubmit={handleSubmit} noValidate>
        <Field id="email" label="Email address">
          <input
            {...fieldAria('email')}
            type="email"
            value={email}
            autoComplete="email"
            onChange={(event) => setEmail(event.target.value)}
          />
        </Field>

        <PasswordField
          id="password"
          label="Password"
          value={password}
          onChange={setPassword}
          autoComplete="current-password"
        />

        <button type="submit" className="button" disabled={submitting}>
          {submitting ? 'Signing in…' : 'Sign in'}
        </button>
      </form>

      <p className="page__footnote">
        <Link to="/forgot-password">Forgot password?</Link>
      </p>

      <p className="page__footnote">
        No account yet? <Link to="/signup">Sign up</Link>.
      </p>
    </main>
  );
}
