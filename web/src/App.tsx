import { Link, Navigate, Route, Routes, useNavigate } from 'react-router-dom';

import { RedirectIfSignedIn, RequireAdmin, RequireAuth } from './components/Guards';
import { AdminDeadlinesPage } from './routes/AdminDeadlinesPage';
import { AdminRemindersPage } from './routes/AdminRemindersPage';
import { DeadlinesPage } from './routes/DeadlinesPage';
import { ForgotPasswordPage } from './routes/ForgotPasswordPage';
import { LoginPage } from './routes/LoginPage';
import { ResetPasswordPage } from './routes/ResetPasswordPage';
import { SignupPage } from './routes/SignupPage';
import { UnsubscribePage } from './routes/UnsubscribePage';
import { VerifyPage } from './routes/VerifyPage';
import { useSession } from './session';

function Nav(): JSX.Element {
  const { status, user, signOut } = useSession();
  const navigate = useNavigate();

  const handleSignOut = async (): Promise<void> => {
    await signOut();
    navigate('/login', { replace: true });
  };

  return (
    <header className="nav">
      <Link to="/" className="nav__brand">
        Campus Deadlines
      </Link>
      <nav className="nav__links">
        {status === 'authenticated' && user ? (
          <>
            {user.role === 'admin' ? (
              <>
                <Link to="/admin/deadlines">Deadlines</Link>
                <Link to="/admin/reminders">Failures</Link>
              </>
            ) : (
              <Link to="/deadlines">My deadlines</Link>
            )}
            <span className="nav__user">{user.email}</span>
            <button type="button" className="button button--secondary" onClick={handleSignOut}>
              Sign out
            </button>
          </>
        ) : status === 'anonymous' ? (
          <>
            <Link to="/login">Sign in</Link>
            <Link to="/signup">Sign up</Link>
          </>
        ) : null}
      </nav>
    </header>
  );
}

function HomeRedirect(): JSX.Element {
  const { status, user } = useSession();
  if (status === 'loading') {
    return <p className="feedback feedback--loading">Loading…</p>;
  }
  if (status === 'anonymous') {
    return <Navigate to="/login" replace />;
  }
  return <Navigate to={user?.role === 'admin' ? '/admin/deadlines' : '/deadlines'} replace />;
}

function NotFound(): JSX.Element {
  return (
    <main className="page">
      <h1>Page not found</h1>
      <p>
        That link does not exist. <Link to="/">Go back</Link>.
      </p>
    </main>
  );
}

export function App(): JSX.Element {
  return (
    <div className="app">
      <Nav />
      <Routes>
        <Route path="/" element={<HomeRedirect />} />
        <Route
          path="/signup"
          element={
            <RedirectIfSignedIn>
              <SignupPage />
            </RedirectIfSignedIn>
          }
        />
        <Route
          path="/login"
          element={
            <RedirectIfSignedIn>
              <LoginPage />
            </RedirectIfSignedIn>
          }
        />
        <Route
          path="/deadlines"
          element={
            <RequireAuth>
              <DeadlinesPage />
            </RequireAuth>
          }
        />
        {/* Reached from an inbox, so these are public: the token is the proof. */}
        <Route path="/verify/:token" element={<VerifyPage />} />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/reset-password/:token" element={<ResetPasswordPage />} />
        <Route path="/unsubscribe/:token" element={<UnsubscribePage />} />
        <Route
          path="/admin/deadlines"
          element={
            <RequireAdmin>
              <AdminDeadlinesPage />
            </RequireAdmin>
          }
        />
        <Route
          path="/admin/reminders"
          element={
            <RequireAdmin>
              <AdminRemindersPage />
            </RequireAdmin>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </div>
  );
}
