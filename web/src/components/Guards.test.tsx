/**
 * Frontend test 9: a non-admin visiting /admin/deadlines is redirected.
 *
 * Validates Requirement 4.6.
 *
 * These guards are for navigation only. The server rejects the same requests
 * independently, which is covered by the backend's Property 16; bypassing a
 * guard here gains nothing.
 */

import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { fetchMe, listDeadlines, listReminders } from '../api/client';
import type { Me } from '../api/types';
import { SessionProvider } from '../session';
import { RequireAdmin, RequireAuth } from './Guards';

vi.mock('../api/client', () => ({
  fetchMe: vi.fn(),
  listDeadlines: vi.fn(),
  listReminders: vi.fn(),
  logout: vi.fn(),
  ApiError: class ApiError extends Error {},
  UnauthorizedError: class UnauthorizedError extends Error {},
}));

const fetchMeMock = vi.mocked(fetchMe);
const listDeadlinesMock = vi.mocked(listDeadlines);
const listRemindersMock = vi.mocked(listReminders);

const student: Me = {
  id: 1,
  name: 'Aryan Verma',
  email: 'aryan@example.com',
  role: 'student',
  branch: 'CSE',
  study_year: 3,
  subscribed: true,
  email_verified: true,
};

const admin: Me = {
  id: 2,
  name: 'Administrator',
  email: 'admin@example.com',
  role: 'admin',
  branch: null,
  study_year: null,
  subscribed: false,
  email_verified: true,
};

function renderAt(path: string): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider>
        <Routes>
          <Route path="/login" element={<h1>Sign in</h1>} />
          <Route
            path="/deadlines"
            element={
              <RequireAuth>
                <h1>Your upcoming deadlines</h1>
              </RequireAuth>
            }
          />
          <Route
            path="/admin/deadlines"
            element={
              <RequireAdmin>
                <h1>Manage deadlines</h1>
              </RequireAdmin>
            }
          />
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  );
}

describe('admin route guard', () => {
  beforeEach(() => {
    fetchMeMock.mockReset();
    listDeadlinesMock.mockReset();
    listRemindersMock.mockReset();
    listDeadlinesMock.mockResolvedValue([]);
    listRemindersMock.mockResolvedValue([]);
  });

  it('redirects a signed-in student away from /admin/deadlines', async () => {
    fetchMeMock.mockResolvedValue(student);
    renderAt('/admin/deadlines');

    // Sent to their own page, not to /login: their session is perfectly valid.
    expect(await screen.findByText('Your upcoming deadlines')).toBeInTheDocument();
    expect(screen.queryByText('Manage deadlines')).not.toBeInTheDocument();
  });

  it('sends an anonymous visitor to the sign-in page', async () => {
    const { UnauthorizedError } = await import('../api/client');
    fetchMeMock.mockRejectedValue(new UnauthorizedError('Not signed in.'));
    renderAt('/admin/deadlines');

    expect(await screen.findByText('Sign in')).toBeInTheDocument();
    expect(screen.queryByText('Manage deadlines')).not.toBeInTheDocument();
  });

  it('lets an admin through', async () => {
    fetchMeMock.mockResolvedValue(admin);
    renderAt('/admin/deadlines');

    expect(await screen.findByText('Manage deadlines')).toBeInTheDocument();
  });

  it('shows a checking state while the session is still unknown', () => {
    fetchMeMock.mockReturnValue(new Promise(() => {}));
    renderAt('/admin/deadlines');

    expect(screen.getByRole('status')).toHaveTextContent('Checking your session…');
    expect(screen.queryByText('Manage deadlines')).not.toBeInTheDocument();
  });

  it('never renders protected content before the role is known', async () => {
    fetchMeMock.mockResolvedValue(student);
    renderAt('/admin/deadlines');

    // Guards against a flash of admin UI during the session fetch.
    expect(screen.queryByText('Manage deadlines')).not.toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText('Your upcoming deadlines')).toBeInTheDocument();
    });
    expect(screen.queryByText('Manage deadlines')).not.toBeInTheDocument();
  });
});

describe('authenticated route guard', () => {
  beforeEach(() => {
    fetchMeMock.mockReset();
    listDeadlinesMock.mockResolvedValue([]);
  });

  it('sends an anonymous visitor to the sign-in page', async () => {
    const { UnauthorizedError } = await import('../api/client');
    fetchMeMock.mockRejectedValue(new UnauthorizedError('Not signed in.'));
    renderAt('/deadlines');

    expect(await screen.findByText('Sign in')).toBeInTheDocument();
  });

  it('lets a signed-in student through', async () => {
    fetchMeMock.mockResolvedValue(student);
    renderAt('/deadlines');

    expect(await screen.findByText('Your upcoming deadlines')).toBeInTheDocument();
  });
});
