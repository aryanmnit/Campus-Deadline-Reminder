import { Link, Navigate, Route, Routes, useNavigate } from 'react-router-dom';

import { RedirectIfSignedIn, RequireAdmin, RequireAuth } from './components/Guards';
import { DeadlinesPage } from './routes/DeadlinesPage';
import { LoginPage } from './routes/LoginPage';
import { SignupPage } from './routes/SignupPage';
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
        <Route
          path="/admin/deadlines"
          element={
            <RequireAdmin>
              <main className="page">
                <h1>Manage deadlines</h1>
                <p>Coming in the next phase.</p>
              </main>
            </RequireAdmin>
          }
        />
        <Route
          path="/admin/reminders"
          element={
            <RequireAdmin>
              <main className="page">
                <h1>Failed reminders</h1>
                <p>Coming in the next phase.</p>
              </main>
            </RequireAdmin>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </div>
  );
}
