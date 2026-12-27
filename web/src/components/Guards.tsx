/**
 * Client-side route guards.
 *
 * These exist for navigation only. Every endpoint enforces the same rules
 * server-side, independently; a guard here is a convenience, not a security
 * boundary, and bypassing it gains nothing.
 */

import { Navigate, useLocation } from 'react-router-dom';
import type { ReactNode } from 'react';

import { Loading } from './Feedback';
import { useSession } from '../session';

export function RequireAuth({ children }: { children: ReactNode }): JSX.Element {
  const { status } = useSession();
  const location = useLocation();

  if (status === 'loading') {
    return <Loading label="Checking your session…" />;
  }
  if (status === 'anonymous') {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return <>{children}</>;
}

export function RequireAdmin({ children }: { children: ReactNode }): JSX.Element {
  const { status, user } = useSession();
  const location = useLocation();

  if (status === 'loading') {
    return <Loading label="Checking your session…" />;
  }
  if (status === 'anonymous') {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  if (user?.role !== 'admin') {
    // A signed-in student lands back on their own page rather than /login,
    // which would wrongly imply their session had expired.
    return <Navigate to="/deadlines" replace />;
  }
  return <>{children}</>;
}

export function RedirectIfSignedIn({ children }: { children: ReactNode }): JSX.Element {
  const { status, user } = useSession();

  if (status === 'loading') {
    return <Loading label="Checking your session…" />;
  }
  if (status === 'authenticated') {
    return <Navigate to={user?.role === 'admin' ? '/admin/deadlines' : '/deadlines'} replace />;
  }
  return <>{children}</>;
}
