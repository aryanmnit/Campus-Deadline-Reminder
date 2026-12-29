/**
 * Validates Requirements 24.4, 24.6 and 24.7.
 *
 * Interaction uses `fireEvent` from @testing-library/react; user-event is not
 * on the approved dependency list.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { PasswordField } from './PasswordField';

function Harness({ onSubmit }: { onSubmit?: () => void } = {}): JSX.Element {
  const [value, setValue] = useState('');
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit?.();
      }}
    >
      <PasswordField label="Password" value={value} onChange={setValue} />
      <button type="submit">Sign in</button>
    </form>
  );
}

describe('PasswordField', () => {
  it('starts concealed', () => {
    render(<Harness />);
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password');
    expect(screen.getByRole('button', { name: 'Show password' })).toBeInTheDocument();
  });

  it('toggles the input type between password and text and back', () => {
    render(<Harness />);
    const input = screen.getByLabelText('Password');

    fireEvent.click(screen.getByRole('button', { name: 'Show password' }));
    expect(input).toHaveAttribute('type', 'text');

    fireEvent.click(screen.getByRole('button', { name: 'Hide password' }));
    expect(input).toHaveAttribute('type', 'password');
  });

  it('changes the accessible label with the state', () => {
    render(<Harness />);

    const show = screen.getByRole('button', { name: 'Show password' });
    expect(show).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(show);

    const hide = screen.getByRole('button', { name: 'Hide password' });
    expect(hide).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('button', { name: 'Show password' })).not.toBeInTheDocument();
  });

  it('keeps the value intact across a toggle', () => {
    render(<Harness />);
    const input = screen.getByLabelText('Password');

    fireEvent.change(input, { target: { value: 'a-strong-passphrase' } });
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }));
    expect(input).toHaveValue('a-strong-passphrase');

    fireEvent.click(screen.getByRole('button', { name: 'Hide password' }));
    expect(input).toHaveValue('a-strong-passphrase');
  });

  it('does not submit the form when toggled', () => {
    const onSubmit = vi.fn();
    render(<Harness onSubmit={onSubmit} />);

    fireEvent.click(screen.getByRole('button', { name: 'Show password' }));
    fireEvent.click(screen.getByRole('button', { name: 'Hide password' }));

    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('is a button of type button, not submit', () => {
    render(<Harness />);
    expect(screen.getByRole('button', { name: 'Show password' })).toHaveAttribute(
      'type',
      'button',
    );
  });

  it('keeps the validation state across a toggle', () => {
    render(
      <PasswordField label="Password" value="short" onChange={() => {}} error="Too short." />,
    );
    const input = screen.getByLabelText('Password');
    expect(input).toHaveAttribute('aria-invalid', 'true');

    fireEvent.click(screen.getByRole('button', { name: 'Show password' }));

    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByText('Too short.')).toBeInTheDocument();
  });

  it('does not take focus automatically', () => {
    render(<Harness />);
    expect(screen.getByRole('button', { name: 'Show password' })).not.toHaveFocus();
  });

  it('starts concealed again on a fresh mount', () => {
    const { unmount } = render(<Harness />);
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }));
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'text');
    unmount();

    render(<Harness />);
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password');
  });
});
