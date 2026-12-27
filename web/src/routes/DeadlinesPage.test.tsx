/**
 * Frontend test 8, part two: the deadline list renders UTC timestamps as the
 * correct IST dates, with days remaining.
 *
 * Validates Requirements 8.1, 8.6 and 8.7.
 */

import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { fetchMe, listDeadlines } from '../api/client';
import type { Deadline, Me } from '../api/types';
import { describeDaysRemaining } from '../lib/datetime';
import { SessionProvider } from '../session';
import { DeadlinesPage } from './DeadlinesPage';

vi.mock('../api/client', () => ({
  fetchMe: vi.fn(),
  listDeadlines: vi.fn(),
  setSubscription: vi.fn(),
  logout: vi.fn(),
  ApiError: class ApiError extends Error {},
  UnauthorizedError: class UnauthorizedError extends Error {},
}));

const fetchMeMock = vi.mocked(fetchMe);
const listDeadlinesMock = vi.mocked(listDeadlines);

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

function deadline(overrides: Partial<Deadline> = {}): Deadline {
  return {
    id: 1,
    title: 'Exam form',
    description: 'Submit the exam form',
    due_at: '2027-01-10T11:30:00Z',
    branch: 'CSE',
    target_admission_year: 2024,
    study_year_at_creation: 3,
    version: 1,
    status: 'active',
    created_at: '2026-12-25T06:00:00Z',
    updated_at: '2026-12-25T06:00:00Z',
    ...overrides,
  };
}

function renderPage(): void {
  render(
    <MemoryRouter>
      <SessionProvider>
        <DeadlinesPage />
      </SessionProvider>
    </MemoryRouter>,
  );
}

describe('deadline list', () => {
  beforeEach(() => {
    vi.useRealTimers();
    fetchMeMock.mockReset();
    listDeadlinesMock.mockReset();
    fetchMeMock.mockResolvedValue(student);
  });

  it('renders a UTC timestamp as its IST date and time', async () => {
    listDeadlinesMock.mockResolvedValue([deadline()]);
    renderPage();

    // 2027-01-10T11:30:00Z is 17:00 IST on 10 January.
    const when = await screen.findByText(/10 Jan 2027/);
    expect(when).toBeInTheDocument();
    expect(when.textContent).toMatch(/5:00/);
    expect(when.textContent).toMatch(/IST/);
    expect(when.textContent).toMatch(/Sunday/);
  });

  it('advances the date when the UTC evening is already tomorrow in IST', async () => {
    listDeadlinesMock.mockResolvedValue([
      deadline({ id: 2, title: 'Fee payment', due_at: '2027-01-03T20:00:00Z' }),
    ]);
    renderPage();

    expect(await screen.findByText(/04 Jan 2027/)).toBeInTheDocument();
  });

  it('shows the days remaining alongside the date', async () => {
    // The countdown arithmetic itself is covered exhaustively in
    // lib/datetime.test.ts, where `now` is injected. Here the component only has
    // to display what the helper returns for the real clock.
    const dueAt = '2027-01-10T11:30:00Z';
    listDeadlinesMock.mockResolvedValue([deadline({ due_at: dueAt })]);
    renderPage();

    const expected = describeDaysRemaining(dueAt);
    expect(await screen.findByText(expected)).toBeInTheDocument();
  });

  it('keeps the machine-readable value in UTC', async () => {
    listDeadlinesMock.mockResolvedValue([deadline()]);
    renderPage();

    await screen.findByText(/10 Jan 2027/);
    const timeElement = document.querySelector('time');
    expect(timeElement).not.toBeNull();
    // Displayed in IST, but the dateTime attribute stays the UTC instant.
    expect(timeElement?.getAttribute('dateTime') ?? timeElement?.getAttribute('datetime')).toBe(
      '2027-01-10T11:30:00Z',
    );
  });

  it('shows a loading state before the response arrives', () => {
    listDeadlinesMock.mockReturnValue(new Promise(() => {}));
    renderPage();
    expect(screen.getByRole('status')).toHaveTextContent('Loading your deadlines…');
  });

  it('shows an error state when the request fails', async () => {
    listDeadlinesMock.mockRejectedValue(new Error('network down'));
    renderPage();
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load your deadlines');
  });

  it('explains an empty list for a student past their fourth year', async () => {
    fetchMeMock.mockResolvedValue({ ...student, study_year: 5 });
    listDeadlinesMock.mockResolvedValue([]);
    renderPage();

    expect(
      await screen.findByText(/batch has finished its fourth year/),
    ).toBeInTheDocument();
  });

  it('shows an ordinary empty state for a current student', async () => {
    listDeadlinesMock.mockResolvedValue([]);
    renderPage();

    expect(await screen.findByText(/No upcoming deadlines/)).toBeInTheDocument();
  });
});
