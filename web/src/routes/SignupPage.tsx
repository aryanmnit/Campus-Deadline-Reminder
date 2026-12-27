import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link } from 'react-router-dom';

import { ApiError, signUp } from '../api/client';
import { BRANCHES, STUDY_YEARS } from '../api/types';
import type { Branch, StudyYear } from '../api/types';
import { ErrorBanner, SuccessBanner } from '../components/Feedback';
import { Field, fieldAria } from '../components/Field';

/** Mirrors the server's bounds so the form can answer before a round trip.
 *  The server remains the authority; this only saves the user a wait. */
const PASSWORD_MIN_CHARS = 10;
const PASSWORD_MAX_BYTES = 72;

type Errors = Partial<Record<'name' | 'email' | 'branch' | 'study_year' | 'password' | 'consent', string>>;

function byteLength(value: string): number {
  return new TextEncoder().encode(value).length;
}

export function validateSignup(values: {
  name: string;
  email: string;
  branch: string;
  studyYear: string;
  password: string;
  consent: boolean;
}): Errors {
  const errors: Errors = {};

  if (values.name.trim() === '') {
    errors.name = 'Enter your name.';
  }

  if (values.email.trim() === '') {
    errors.email = 'Enter your email address.';
  } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(values.email.trim())) {
    errors.email = 'Enter a valid email address.';
  }

  if (values.branch === '') {
    errors.branch = 'Choose your branch.';
  }

  if (values.studyYear === '') {
    errors.study_year = 'Choose your year of study.';
  }

  if (values.password.length < PASSWORD_MIN_CHARS) {
    errors.password = `Use at least ${PASSWORD_MIN_CHARS} characters.`;
  } else if (byteLength(values.password) > PASSWORD_MAX_BYTES) {
    // Measured in bytes, not characters: accented and non-Latin letters take
    // more than one byte each and bcrypt ignores anything past 72.
    errors.password = `Too long: ${PASSWORD_MAX_BYTES} bytes maximum.`;
  }

  if (!values.consent) {
    errors.consent = 'Tick the box to agree to receive reminders.';
  }

  return errors;
}

export function SignupPage(): JSX.Element {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [branch, setBranch] = useState('');
  const [studyYear, setStudyYear] = useState('');
  const [password, setPassword] = useState('');
  const [consent, setConsent] = useState(false);

  const [errors, setErrors] = useState<Errors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitted, setSubmitted] = useState(false);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setFormError(null);

    const found = validateSignup({ name, email, branch, studyYear, password, consent });
    setErrors(found);
    if (Object.keys(found).length > 0) {
      return;
    }

    setSubmitting(true);
    try {
      await signUp({
        name: name.trim(),
        email: email.trim(),
        branch: branch as Branch,
        study_year: Number(studyYear) as StudyYear,
        password,
        consent,
      });
      setSubmitted(true);
    } catch (error) {
      if (error instanceof ApiError) {
        const fieldErrors = error.fieldErrors;
        if (Object.keys(fieldErrors).length > 0) {
          setErrors(fieldErrors as Errors);
        } else {
          setFormError(error.message);
        }
      } else {
        setFormError('Could not reach the server. Check your connection and try again.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  if (submitted) {
    return (
      <main className="page page--narrow">
        <h1>Check your inbox</h1>
        <SuccessBanner message="If that address can be used, a confirmation link is on its way." />
        <p>
          Open the link to confirm your address. Until you do, no reminders are sent. The link
          expires in 24 hours.
        </p>
        <p>
          Already confirmed? <Link to="/login">Sign in</Link>.
        </p>
      </main>
    );
  }

  return (
    <main className="page page--narrow">
      <h1>Sign up for deadline reminders</h1>
      <p className="page__lede">
        You will get an email 7 days and 1 day before each deadline for your branch and year.
      </p>

      {formError ? <ErrorBanner message={formError} /> : null}

      <form onSubmit={handleSubmit} noValidate>
        <Field id="name" label="Full name" error={errors.name}>
          <input
            {...fieldAria('name', errors.name)}
            type="text"
            value={name}
            autoComplete="name"
            onChange={(event) => setName(event.target.value)}
          />
        </Field>

        <Field id="email" label="Email address" error={errors.email}>
          <input
            {...fieldAria('email', errors.email)}
            type="email"
            value={email}
            autoComplete="email"
            onChange={(event) => setEmail(event.target.value)}
          />
        </Field>

        <Field id="branch" label="Branch" error={errors.branch}>
          <select
            {...fieldAria('branch', errors.branch)}
            value={branch}
            onChange={(event) => setBranch(event.target.value)}
          >
            <option value="">Choose your branch</option>
            {BRANCHES.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </Field>

        <Field id="study_year" label="Year of study" error={errors.study_year}>
          <select
            {...fieldAria('study_year', errors.study_year)}
            value={studyYear}
            onChange={(event) => setStudyYear(event.target.value)}
          >
            <option value="">Choose your year</option>
            {STUDY_YEARS.map((option) => (
              <option key={option} value={option}>
                Year {option}
              </option>
            ))}
          </select>
        </Field>

        <Field
          id="password"
          label="Password"
          error={errors.password}
          hint={`At least ${PASSWORD_MIN_CHARS} characters.`}
        >
          <input
            {...fieldAria('password', errors.password, 'At least 10 characters.')}
            type="password"
            value={password}
            autoComplete="new-password"
            onChange={(event) => setPassword(event.target.value)}
          />
        </Field>

        <div className={`field field--checkbox${errors.consent ? ' field--invalid' : ''}`}>
          <label htmlFor="consent">
            <input
              id="consent"
              type="checkbox"
              checked={consent}
              aria-invalid={Boolean(errors.consent)}
              aria-describedby={errors.consent ? 'consent-error' : undefined}
              onChange={(event) => setConsent(event.target.checked)}
            />
            I agree to receive deadline reminder emails, and I can unsubscribe at any time.
          </label>
          {errors.consent ? (
            <p className="field__error" id="consent-error" role="alert">
              {errors.consent}
            </p>
          ) : null}
        </div>

        <button type="submit" className="button" disabled={submitting}>
          {submitting ? 'Creating your account…' : 'Create account'}
        </button>
      </form>

      <p className="page__footnote">
        Already have an account? <Link to="/login">Sign in</Link>.
      </p>
    </main>
  );
}
