/**
 * Session state, loaded once at mount.
 *
 * The JWT lives in an httpOnly cookie that JavaScript cannot read, so the app
 * has no way to know who it is except by asking the server. That is what
 * `GET /api/auth/me` is for.
 */

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';

import { fetchMe, logout as logoutRequest, UnauthorizedError } from './api/client';
import type { Me } from './api/types';

export type SessionStatus = 'loading' | 'authenticated' | 'anonymous';

interface SessionValue {
  status: SessionStatus;
  user: Me | null;
  /** Re-reads the session, e.g. after login or a profile change. */
  refresh: () => Promise<void>;
  signOut: () => Promise<void>;
  /** Applies a locally known change without a round trip. */
  patchUser: (changes: Partial<Me>) => void;
}

const SessionContext = createContext<SessionValue | undefined>(undefined);

export function SessionProvider({ children }: { children: ReactNode }): JSX.Element {
  const [status, setStatus] = useState<SessionStatus>('loading');
  const [user, setUser] = useState<Me | null>(null);

  const refresh = useCallback(async () => {
    try {
      const me = await fetchMe();
      setUser(me);
      setStatus('authenticated');
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        setUser(null);
        setStatus('anonymous');
        return;
      }
      // A network or server failure is not the same as being signed out; the
      // pages render their own error state rather than silently redirecting.
      setStatus('anonymous');
      setUser(null);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const signOut = useCallback(async () => {
    try {
      await logoutRequest();
    } finally {
      setUser(null);
      setStatus('anonymous');
    }
  }, []);

  const patchUser = useCallback((changes: Partial<Me>) => {
    setUser((current) => (current ? { ...current, ...changes } : current));
  }, []);

  const value = useMemo<SessionValue>(
    () => ({ status, user, refresh, signOut, patchUser }),
    [status, user, refresh, signOut, patchUser],
  );

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionValue {
  const value = useContext(SessionContext);
  if (value === undefined) {
    throw new Error('useSession must be used inside a SessionProvider.');
  }
  return value;
}
