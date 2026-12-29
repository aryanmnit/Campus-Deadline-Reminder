/**
 * The only module that knows API URLs.
 *
 * Components never call `fetch`. Every request carries the session cookie via
 * `credentials: 'same-origin'`, which works because nginx serves this bundle and
 * the API from one origin. Non-2xx responses throw, so a caller cannot ignore a
 * failure by accident.
 */

import type {
  Deadline,
  DeadlineCreateRequest,
  DeadlineUpdateRequest,
  ErrorDetail,
  FieldError,
  LoginRequest,
  Me,
  MessageResponse,
  Reminder,
  ReminderStatus,
  StudentCreateRequest,
  StudentUpdateRequest,
} from './types';

/** A non-2xx response. `fieldErrors` is populated for 422 validation failures. */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: ErrorDetail;

  constructor(status: number, detail: ErrorDetail) {
    super(typeof detail === 'string' ? detail : 'Please correct the highlighted fields.');
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }

  /** Field name to message, for rendering errors beside inputs. */
  get fieldErrors(): Record<string, string> {
    if (typeof this.detail === 'string') {
      return {};
    }
    const errors: Record<string, string> = {};
    for (const item of this.detail) {
      // loc is like ["body", "email"]; the last string element names the field.
      const field = [...item.loc].reverse().find((part) => typeof part === 'string');
      if (typeof field === 'string' && field !== 'body') {
        errors[field] = item.msg;
      }
    }
    return errors;
  }
}

/** 401 from any endpoint. The router turns this into a redirect to /login. */
export class UnauthorizedError extends ApiError {
  constructor(detail: ErrorDetail) {
    super(401, detail);
    this.name = 'UnauthorizedError';
  }
}

function isFieldErrorList(value: unknown): value is FieldError[] {
  return (
    Array.isArray(value) &&
    value.every(
      (item) => typeof item === 'object' && item !== null && 'msg' in item && 'loc' in item,
    )
  );
}

async function readDetail(response: Response): Promise<ErrorDetail> {
  try {
    const body: unknown = await response.json();
    if (typeof body === 'object' && body !== null && 'detail' in body) {
      const detail = (body as { detail: unknown }).detail;
      if (typeof detail === 'string') {
        return detail;
      }
      if (isFieldErrorList(detail)) {
        return detail;
      }
    }
  } catch {
    // A non-JSON error body, e.g. an nginx 502 page.
  }
  return `Request failed with status ${response.status}.`;
}

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

async function request<TResponse>(
  method: Method,
  path: string,
  body?: unknown,
): Promise<TResponse> {
  const response = await fetch(path, {
    method,
    credentials: 'same-origin',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });

  if (!response.ok) {
    const detail = await readDetail(response);
    throw response.status === 401 ? new UnauthorizedError(detail) : new ApiError(response.status, detail);
  }

  if (response.status === 204) {
    return undefined as TResponse;
  }
  return (await response.json()) as TResponse;
}

// --- Auth ---------------------------------------------------------------

export const login = (payload: LoginRequest): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/auth/login', payload);

export const logout = (): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/auth/logout');

export const fetchMe = (): Promise<Me> => request<Me>('GET', '/api/auth/me');

// --- Students -----------------------------------------------------------

export const signUp = (payload: StudentCreateRequest): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/students', payload);

export const updateProfile = (payload: StudentUpdateRequest): Promise<Me> =>
  request<Me>('PATCH', '/api/students/me', payload);

// --- Verification -------------------------------------------------------

export const verifyEmail = (token: string): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/verification/verify', { token });

// --- Password reset -----------------------------------------------------

export const requestPasswordReset = (email: string): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/auth/password-reset/request', { email });

export const confirmPasswordReset = (
  token: string,
  password: string,
): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/auth/password-reset/confirm', { token, password });

export const resendVerification = (email: string): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/verification/resend', { email });

// --- Deadlines ----------------------------------------------------------

export const listDeadlines = (params?: {
  status?: string;
  from?: string;
  to?: string;
}): Promise<Deadline[]> => {
  const query = new URLSearchParams();
  if (params?.status) query.set('status', params.status);
  if (params?.from) query.set('from', params.from);
  if (params?.to) query.set('to', params.to);
  const suffix = query.toString() ? `?${query.toString()}` : '';
  return request<Deadline[]>('GET', `/api/deadlines${suffix}`);
};

export const createDeadline = (payload: DeadlineCreateRequest): Promise<Deadline> =>
  request<Deadline>('POST', '/api/deadlines', payload);

export const replaceDeadline = (id: number, payload: DeadlineUpdateRequest): Promise<Deadline> =>
  request<Deadline>('PUT', `/api/deadlines/${id}`, payload);

export const cancelDeadline = (id: number): Promise<MessageResponse> =>
  request<MessageResponse>('DELETE', `/api/deadlines/${id}`);

// --- Reminders ----------------------------------------------------------

export const listReminders = (status: ReminderStatus = 'failed'): Promise<Reminder[]> =>
  request<Reminder[]>('GET', `/api/reminders?status=${status}`);

// --- Subscription -------------------------------------------------------

export const unsubscribe = (token: string): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/unsubscribe', { token });

export const setSubscription = (subscribed: boolean): Promise<MessageResponse> =>
  request<MessageResponse>('POST', '/api/subscription', { subscribed });
