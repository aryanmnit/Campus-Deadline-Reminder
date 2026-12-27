/** A labelled input with its validation message, wired for screen readers. */

import type { ReactNode } from 'react';

interface FieldProps {
  id: string;
  label: string;
  error?: string | undefined;
  hint?: string | undefined;
  children: ReactNode;
}

export function Field({ id, label, error, hint, children }: FieldProps): JSX.Element {
  const errorId = `${id}-error`;
  const hintId = `${id}-hint`;
  return (
    <div className={`field${error ? ' field--invalid' : ''}`}>
      <label htmlFor={id}>{label}</label>
      {children}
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

/** Attributes every input needs so its label, hint and error are announced. */
export function fieldAria(
  id: string,
  error?: string | undefined,
  hint?: string | undefined,
): { id: string; 'aria-invalid': boolean; 'aria-describedby': string | undefined } {
  const described = [hint ? `${id}-hint` : null, error ? `${id}-error` : null]
    .filter((part): part is string => part !== null)
    .join(' ');
  return {
    id,
    'aria-invalid': Boolean(error),
    'aria-describedby': described === '' ? undefined : described,
  };
}
