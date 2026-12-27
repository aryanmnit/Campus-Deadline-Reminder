/**
 * Frontend test 7: the signup form shows field-level validation errors and
 * blocks submit without consent.
 *
 * Validates Requirements 1.3 and 1.6.
 *
 * Interaction uses `fireEvent` from @testing-library/react rather than
 * user-event, which is not on the approved dependency list.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { signUp } from '../api/client';
import { SignupPage, validateSignup } from './SignupPage';

vi.mock('../api/client', () => ({
  signUp: vi.fn(),
  ApiError: class ApiError extends Error {
    status = 400;
    detail = '';
    get fieldErrors(): Record<string, string> {
      return {};
    }
  },
}));

const signUpMock = vi.mocked(signUp);

function renderPage(): void {
  render(
    <MemoryRouter>
      <SignupPage />
    </MemoryRouter>,
  );
}

function fillValidFields(): void {
  fireEvent.change(screen.getByLabelText('Full name'), { target: { value: 'Aryan Verma' } });
  fireEvent.change(screen.getByLabelText('Email address'), {
    target: { value: 'aryan@example.com' },
  });
  fireEvent.change(screen.getByLabelText('Branch'), { target: { value: 'CSE' } });
  fireEvent.change(screen.getByLabelText('Year of study'), { target: { value: '3' } });
  fireEvent.change(screen.getByLabelText('Password'), {
    target: { value: 'a-strong-passphrase' },
  });
}

function submit(): void {
  fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
}

function tickConsent(): void {
  fireEvent.click(screen.getByLabelText(/I agree to receive deadline reminder emails/));
}

describe('signup validation', () => {
  beforeEach(() => {
    signUpMock.mockReset();
    signUpMock.mockResolvedValue({ message: 'Check your inbox.' });
  });

  it('shows a field-level error for every empty field and does not submit', async () => {
    renderPage();
    submit();

    expect(await screen.findByText('Enter your name.')).toBeInTheDocument();
    expect(screen.getByText('Enter your email address.')).toBeInTheDocument();
    expect(screen.getByText('Choose your branch.')).toBeInTheDocument();
    expect(screen.getByText('Choose your year of study.')).toBeInTheDocument();
    expect(screen.getByText('Use at least 10 characters.')).toBeInTheDocument();
    expect(screen.getByText('Tick the box to agree to receive reminders.')).toBeInTheDocument();

    expect(signUpMock).not.toHaveBeenCalled();
  });

  it('blocks submit when every field is valid but consent is unticked', async () => {
    renderPage();
    fillValidFields();
    submit();

    expect(
      await screen.findByText('Tick the box to agree to receive reminders.'),
    ).toBeInTheDocument();
    expect(signUpMock).not.toHaveBeenCalled();
  });

  it('submits once consent is ticked', async () => {
    renderPage();
    fillValidFields();
    tickConsent();
    submit();

    await waitFor(() => {
      expect(signUpMock).toHaveBeenCalledWith({
        name: 'Aryan Verma',
        email: 'aryan@example.com',
        branch: 'CSE',
        study_year: 3,
        password: 'a-strong-passphrase',
        consent: true,
      });
    });

    expect(await screen.findByText('Check your inbox')).toBeInTheDocument();
  });

  it('rejects a malformed email address before contacting the server', async () => {
    renderPage();
    fillValidFields();
    fireEvent.change(screen.getByLabelText('Email address'), {
      target: { value: 'not-an-email' },
    });
    tickConsent();
    submit();

    expect(await screen.findByText('Enter a valid email address.')).toBeInTheDocument();
    expect(signUpMock).not.toHaveBeenCalled();
  });

  it('marks invalid inputs for assistive technology', async () => {
    renderPage();
    submit();

    await waitFor(() => {
      expect(screen.getByLabelText('Full name')).toHaveAttribute('aria-invalid', 'true');
    });
    expect(screen.getByLabelText('Email address')).toHaveAttribute('aria-invalid', 'true');
  });
});

describe('validateSignup', () => {
  const valid = {
    name: 'Aryan Verma',
    email: 'aryan@example.com',
    branch: 'CSE',
    studyYear: '3',
    password: 'a-strong-passphrase',
    consent: true,
  };

  it('accepts a complete form', () => {
    expect(validateSignup(valid)).toEqual({});
  });

  it('rejects a password under ten characters', () => {
    expect(validateSignup({ ...valid, password: 'short' }).password).toBe(
      'Use at least 10 characters.',
    );
  });

  it('measures the password ceiling in bytes, not characters', () => {
    // 30 Devanagari characters are 90 UTF-8 bytes. bcrypt ignores anything past
    // 72, so a character count alone would let this through.
    const multibyte = 'अ'.repeat(30);
    expect(multibyte.length).toBeLessThan(72);
    expect(new TextEncoder().encode(multibyte).length).toBeGreaterThan(72);
    expect(validateSignup({ ...valid, password: multibyte }).password).toBe(
      'Too long: 72 bytes maximum.',
    );
  });

  it('requires consent', () => {
    expect(validateSignup({ ...valid, consent: false }).consent).toBe(
      'Tick the box to agree to receive reminders.',
    );
  });
});
