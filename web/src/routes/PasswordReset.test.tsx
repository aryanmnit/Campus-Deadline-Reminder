/**
 * Validates Requirement 25.12.
 *
 * The forgot form shows a confirmation that reveals nothing about whether the
 * address is registered, and the reset form blocks a password under ten
 * characters before contacting the server.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { confirmPasswordReset, requestPasswordReset } from '../api/client';
import { ForgotPasswordPage } from './ForgotPasswordPage';
import { ResetPasswordPage, validateNewPassword } from './ResetPasswordPage';

vi.mock('../api/client', () => ({
  requestPasswordReset: vi.fn(),
  confirmPasswordReset: vi.fn(),
  ApiError: class ApiError extends Error {
    status = 400;
    detail = '';
    get fieldErrors(): Record<string, string> {
      return {};
    }
  },
}));

const requestMock = vi.mocked(requestPasswordReset);
const confirmMock = vi.mocked(confirmPasswordReset);

const GENERIC_CONFIRMATION =
  'If that address is registered, a password reset link is on its way.';

describe('forgot password form', () => {
  beforeEach(() => {
    requestMock.mockReset();
    requestMock.mockResolvedValue({ message: GENERIC_CONFIRMATION });
  });

  function renderPage(): void {
    render(
      <MemoryRouter>
        <ForgotPasswordPage />
      </MemoryRouter>,
    );
  }

  it('shows the generic confirmation for a registered address', async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText('Email address'), {
      target: { value: 'registered@example.com' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Email me a reset link' }));

    expect(await screen.findByText(GENERIC_CONFIRMATION)).toBeInTheDocument();
  });

  it('shows the identical confirmation for an unregistered address', async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText('Email address'), {
      target: { value: 'nobody@example.com' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Email me a reset link' }));

    // Byte-identical wording: the page must not be an existence oracle.
    expect(await screen.findByText(GENERIC_CONFIRMATION)).toBeInTheDocument();
    expect(screen.queryByText(/not found/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/no account/i)).not.toBeInTheDocument();
  });

  it('validates the address before contacting the server', async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText('Email address'), {
      target: { value: 'not-an-email' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Email me a reset link' }));

    expect(await screen.findByText('Enter a valid email address.')).toBeInTheDocument();
    expect(requestMock).not.toHaveBeenCalled();
  });

  it('requires an address', async () => {
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Email me a reset link' }));

    expect(await screen.findByText('Enter your email address.')).toBeInTheDocument();
    expect(requestMock).not.toHaveBeenCalled();
  });
});

describe('reset password form', () => {
  beforeEach(() => {
    confirmMock.mockReset();
    confirmMock.mockResolvedValue({ message: 'Your password has been changed.' });
  });

  function renderPage(token = 'a-valid-looking-token'): void {
    render(
      <MemoryRouter initialEntries={[`/reset-password/${token}`]}>
        <Routes>
          <Route path="/reset-password/:token" element={<ResetPasswordPage />} />
          <Route path="/login" element={<h1>Sign in</h1>} />
        </Routes>
      </MemoryRouter>,
    );
  }

  it('blocks a password under ten characters', async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'short' } });
    fireEvent.change(screen.getByLabelText('Confirm new password'), {
      target: { value: 'short' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Set new password' }));

    expect(await screen.findByText('Use at least 10 characters.')).toBeInTheDocument();
    expect(confirmMock).not.toHaveBeenCalled();
  });

  it('blocks a mismatched confirmation', async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText('New password'), {
      target: { value: 'a-strong-passphrase' },
    });
    fireEvent.change(screen.getByLabelText('Confirm new password'), {
      target: { value: 'a-different-passphrase' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Set new password' }));

    expect(await screen.findByText('The two passwords do not match.')).toBeInTheDocument();
    expect(confirmMock).not.toHaveBeenCalled();
  });

  it('submits a valid password with the token from the URL', async () => {
    renderPage('token-from-the-email');
    fireEvent.change(screen.getByLabelText('New password'), {
      target: { value: 'a-strong-passphrase' },
    });
    fireEvent.change(screen.getByLabelText('Confirm new password'), {
      target: { value: 'a-strong-passphrase' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Set new password' }));

    await waitFor(() => {
      expect(confirmMock).toHaveBeenCalledWith('token-from-the-email', 'a-strong-passphrase');
    });
    // No session is established; the user is pointed at sign-in.
    expect(await screen.findByText('Password changed')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Go to sign in' })).toBeInTheDocument();
  });

  it('offers both password inputs with a reveal toggle', () => {
    renderPage();
    expect(screen.getAllByRole('button', { name: 'Show password' })).toHaveLength(2);
  });
});

describe('validateNewPassword', () => {
  it('accepts a long enough matching password', () => {
    expect(validateNewPassword('a-strong-passphrase', 'a-strong-passphrase')).toBeUndefined();
  });

  it('rejects anything under ten characters', () => {
    expect(validateNewPassword('nine-char', 'nine-char')).toBe('Use at least 10 characters.');
  });

  it('measures the ceiling in bytes, not characters', () => {
    const multibyte = 'अ'.repeat(30);
    expect(multibyte.length).toBeLessThan(72);
    expect(validateNewPassword(multibyte, multibyte)).toBe('Too long: 72 bytes maximum.');
  });
});
