/**
 * Frontend test 8, part one: UTC timestamps convert to the correct IST values.
 *
 * Validates Requirement 8.6.
 */

import { describe, expect, it } from 'vitest';

import {
  daysRemaining,
  describeDaysRemaining,
  formatIstDate,
  formatIstDateTime,
  istLocalInputToUtcIso,
  utcIsoToIstLocalInput,
} from './datetime';

describe('IST formatting', () => {
  it('renders a UTC instant at its IST wall clock', () => {
    // 2027-01-10 11:30 UTC is 17:00 IST the same day.
    expect(formatIstDateTime('2027-01-10T11:30:00Z')).toContain('10 Jan 2027');
    expect(formatIstDateTime('2027-01-10T11:30:00Z')).toMatch(/5:00/);
  });

  it('rolls the date forward when UTC evening is IST tomorrow', () => {
    // 20:00 UTC on 3 Jan is 01:30 IST on 4 Jan: the date must advance.
    expect(formatIstDate('2027-01-03T20:00:00Z')).toBe('04 Jan 2027');
    expect(formatIstDate('2027-01-03T18:00:00Z')).toBe('03 Jan 2027');
  });

  it('places the 09:00 IST send time on the expected day', () => {
    // The worker stores 03:30 UTC for a 09:00 IST send.
    expect(formatIstDateTime('2027-01-03T03:30:00Z')).toMatch(/03 Jan 2027.*9:00/);
  });

  it('does not depend on the machine time zone', () => {
    // Formatting is pinned to Asia/Kolkata, so the same input always yields the
    // same output wherever the test runs.
    expect(formatIstDate('2027-06-15T18:29:00Z')).toBe('15 Jun 2027');
    expect(formatIstDate('2027-06-15T18:31:00Z')).toBe('16 Jun 2027');
  });
});

describe('daysRemaining', () => {
  it('counts whole IST calendar days, not elapsed hours', () => {
    const now = new Date('2027-01-03T04:00:00Z'); // 09:30 IST on 3 Jan
    // 10 Jan 11:30 UTC is 17:00 IST on 10 Jan: seven calendar days later.
    expect(daysRemaining('2027-01-10T11:30:00Z', now)).toBe(7);
  });

  it('calls a deadline later today zero days away', () => {
    const now = new Date('2027-01-10T04:00:00Z'); // 09:30 IST
    expect(daysRemaining('2027-01-10T11:30:00Z', now)).toBe(0);
  });

  it('calls tomorrow one day away even when under 24 hours off', () => {
    const now = new Date('2027-01-09T16:00:00Z'); // 21:30 IST on 9 Jan
    // 03:30 IST on 10 Jan is 6 hours later but the next calendar day.
    expect(daysRemaining('2027-01-09T22:00:00Z', now)).toBe(1);
  });

  it('describes the countdown in words', () => {
    const now = new Date('2027-01-03T04:00:00Z');
    expect(describeDaysRemaining('2027-01-10T11:30:00Z', now)).toBe('in 7 days');
    expect(describeDaysRemaining('2027-01-04T11:30:00Z', now)).toBe('tomorrow');
    expect(describeDaysRemaining('2027-01-03T11:30:00Z', now)).toBe('today');
  });
});

describe('admin datetime-local round trip', () => {
  it('treats the entered wall clock as IST', () => {
    // An admin typing 10 Jan 17:00 means 17:00 IST, which is 11:30 UTC.
    expect(istLocalInputToUtcIso('2027-01-10T17:00')).toBe('2027-01-10T11:30:00.000Z');
  });

  it('round trips back to the same input value', () => {
    const entered = '2027-01-10T17:00';
    expect(utcIsoToIstLocalInput(istLocalInputToUtcIso(entered))).toBe(entered);
  });

  it('handles midnight without wrapping to hour 24', () => {
    const entered = '2027-01-10T00:00';
    expect(utcIsoToIstLocalInput(istLocalInputToUtcIso(entered))).toBe(entered);
  });
});
