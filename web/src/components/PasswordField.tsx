import { useId, useState } from 'react';

/**
 * A password input with a reveal control inside the field.
 *
 * Typing a password blind on a phone keyboard is the main reason sign-in fails
 * for a password the user actually knows, so every password input in this app
 * uses this component.
 *
 * Two details matter for correctness rather than looks:
 *
 * - The control is `type="button"`. A bare `<button>` inside a form defaults to
 *   `submit`, so revealing the password would submit the form.
 * - Revealing changes only the input's `type`. The value, the caret position
 *   and the validation state are untouched, so a toggle mid-correction does not
 *   lose the user's place.
 *
 * The revealed state lives in component state, so it resets to concealed on
 * every mount and is never carried across a navigation.
 */

interface PasswordFieldProps {
  id?: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string | undefined;
  hint?: string | undefined;
  autoComplete?: 'current-password' | 'new-password';
  placeholder?: string;
}

export function PasswordField({
  id,
  label,
  value,
  onChange,
  error,
  hint,
  autoComplete = 'current-password',
  placeholder,
}: PasswordFieldProps): JSX.Element {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const [revealed, setRevealed] = useState(false);

  const hintId = `${inputId}-hint`;
  const errorId = `${inputId}-error`;
  const describedBy =
    [hint ? hintId : null, error ? errorId : null].filter((part) => part !== null).join(' ') ||
    undefined;

  return (
    <div className={`field password-field${error ? ' field--invalid' : ''}`}>
      <label htmlFor={inputId}>{label}</label>

      <div className="password-field__control">
        <input
          id={inputId}
          type={revealed ? 'text' : 'password'}
          value={value}
          autoComplete={autoComplete}
          placeholder={placeholder}
          aria-invalid={Boolean(error)}
          aria-describedby={describedBy}
          onChange={(event) => onChange(event.target.value)}
        />
        <button
          // Never `submit`: that is the default for a button inside a form.
          type="button"
          className="password-field__toggle"
          onClick={() => setRevealed((current) => !current)}
          aria-label={revealed ? 'Hide password' : 'Show password'}
          aria-pressed={revealed}
          // Not in the tab order ahead of the submit button, and never focused
          // automatically.
          tabIndex={0}
        >
          {revealed ? 'Hide' : 'Show'}
        </button>
      </div>

      {hint ? (
        <p className="field__hint" id={hintId}>
          {hint}
        </p>
      ) : null}
      {error ? (
        <p className="field__error" id={errorId} role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
