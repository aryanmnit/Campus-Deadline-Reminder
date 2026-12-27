/**
 * Display formatting for UTC timestamps.
 *
 * The API returns ISO-8601 UTC; students read Indian time. All conversion goes
 * through `Intl.DateTimeFormat` with an explicit `Asia/Kolkata` time zone -
 * never the viewer's local zone, which would show a classmate abroad the wrong
 * date, and never a hard-coded +05:30.
 */

export const IST_TIME_ZONE = 'Asia/Kolkata';

const DATE_TIME = new Intl.DateTimeFormat('en-IN', {
  timeZone: IST_TIME_ZONE,
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  hour12: true,
});

const DATE_ONLY = new Intl.DateTimeFormat('en-IN', {
  timeZone: IST_TIME_ZONE,
  day: '2-digit',
  month: 'short',
  year: 'numeric',
});

const WEEKDAY = new Intl.DateTimeFormat('en-IN', {
  timeZone: IST_TIME_ZONE,
  weekday: 'long',
});

/** "10 Jan 2027, 5:00 pm" */
export function formatIstDateTime(isoUtc: string): string {
  return DATE_TIME.format(new Date(isoUtc));
}

/** "10 Jan 2027" */
export function formatIstDate(isoUtc: string): string {
  return DATE_ONLY.format(new Date(isoUtc));
}

/** "Sunday" */
export function formatIstWeekday(isoUtc: string): string {
  return WEEKDAY.format(new Date(isoUtc));
}

/**
 * Whole days from now until `isoUtc`, counted by IST calendar date rather than
 * by elapsed hours.
 *
 * A deadline at 09:00 tomorrow is "1 day" away even when that is 16 hours off,
 * because students think in dates, not durations.
 */
export function daysRemaining(isoUtc: string, now: Date = new Date()): number {
  const target = istCalendarDay(new Date(isoUtc));
  const today = istCalendarDay(now);
  const msPerDay = 24 * 60 * 60 * 1000;
  return Math.round((target.getTime() - today.getTime()) / msPerDay);
}

/** Midnight of the instant's IST calendar date, as a UTC-based Date. */
function istCalendarDay(instant: Date): Date {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: IST_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(instant);
  // en-CA yields YYYY-MM-DD, which Date parses as UTC midnight.
  return new Date(`${parts}T00:00:00Z`);
}

/** "in 7 days", "tomorrow", "today", "3 days ago" */
export function describeDaysRemaining(isoUtc: string, now: Date = new Date()): string {
  const days = daysRemaining(isoUtc, now);
  if (days === 0) return 'today';
  if (days === 1) return 'tomorrow';
  if (days === -1) return 'yesterday';
  if (days > 1) return `in ${days} days`;
  return `${Math.abs(days)} days ago`;
}

/**
 * Convert a `datetime-local` input value, which the browser gives in the
 * viewer's zone with no offset, into the IST instant the admin meant, as ISO
 * UTC for the API.
 *
 * An admin setting "10 Jan, 17:00" means 17:00 IST regardless of where they are.
 */
export function istLocalInputToUtcIso(localValue: string): string {
  const [datePart = '', timePart = '00:00'] = localValue.split('T');
  const [year = '0', month = '1', day = '1'] = datePart.split('-');
  const [hour = '0', minute = '0'] = timePart.split(':');

  // IST is UTC+05:30 year round; India observes no daylight saving. Stating the
  // offset explicitly is what makes the entered wall clock mean IST.
  const iso = `${year}-${month}-${day}T${hour.padStart(2, '0')}:${minute.padStart(2, '0')}:00+05:30`;
  return new Date(iso).toISOString();
}

/** Inverse of {@link istLocalInputToUtcIso}, for pre-filling an edit form. */
export function utcIsoToIstLocalInput(isoUtc: string): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: IST_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(new Date(isoUtc));

  const lookup = (type: Intl.DateTimeFormatPartTypes): string =>
    parts.find((part) => part.type === type)?.value ?? '00';

  const hour = lookup('hour') === '24' ? '00' : lookup('hour');
  return `${lookup('year')}-${lookup('month')}-${lookup('day')}T${hour}:${lookup('minute')}`;
}
