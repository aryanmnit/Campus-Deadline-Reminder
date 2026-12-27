/**
 * Every API request and response shape, mirroring api/schemas.py.
 *
 * Timestamps are ISO-8601 UTC strings on the wire. The browser converts them to
 * Asia/Kolkata for display; nothing here stores or sends local time.
 */

export const BRANCHES = ['CSE', 'ECE', 'ME', 'CE', 'EE', 'IT'] as const;
export type Branch = (typeof BRANCHES)[number];

export const STUDY_YEARS = [1, 2, 3, 4] as const;
export type StudyYear = (typeof STUDY_YEARS)[number];

export type UserRole = 'student' | 'admin';
export type DeadlineStatus = 'active' | 'cancelled';
export type ReminderStatus = 'pending' | 'claimed' | 'sent' | 'failed' | 'cancelled';

/** `GET /api/auth/me` */
export interface Me {
  id: number;
  name: string;
  email: string;
  role: UserRole;
  /** Null for admins, who belong to no cohort. */
  branch: Branch | null;
  /** Derived from admission_year at read time. May exceed 4 for alumni. */
  study_year: number | null;
  subscribed: boolean;
  email_verified: boolean;
}

export interface MessageResponse {
  message: string;
}

export interface StudentCreateRequest {
  name: string;
  email: string;
  branch: Branch;
  study_year: StudyYear;
  password: string;
  consent: boolean;
}

export interface StudentUpdateRequest {
  name?: string;
  branch?: Branch;
  study_year?: StudyYear;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface Deadline {
  id: number;
  title: string;
  description: string;
  /** ISO-8601 UTC. */
  due_at: string;
  branch: Branch | null;
  target_admission_year: number | null;
  study_year_at_creation: number | null;
  version: number;
  status: DeadlineStatus;
  created_at: string;
  updated_at: string;
}

export interface DeadlineCreateRequest {
  title: string;
  description: string;
  /** ISO-8601 UTC. */
  due_at: string;
  /** Null means every branch. */
  branch: Branch | null;
  /** Null means every year. */
  study_year: StudyYear | null;
}

export type DeadlineUpdateRequest = DeadlineCreateRequest;

export interface Reminder {
  id: number;
  deadline_id: number;
  deadline_title: string;
  user_id: number;
  student_name: string;
  student_email: string;
  days_before: number;
  send_at: string;
  next_attempt_at: string;
  status: ReminderStatus;
  attempts: number;
  failure_count: number;
  last_attempted_at: string | null;
  last_error: string | null;
}

/** FastAPI's error envelope. `detail` is a string for our own raises, or a
 *  list of field errors for Pydantic validation failures. */
export interface FieldError {
  loc: (string | number)[];
  msg: string;
  type: string;
}

export type ErrorDetail = string | FieldError[];

export interface ErrorResponse {
  detail: ErrorDetail;
}
