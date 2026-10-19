import { NavLink, Outlet } from 'react-router-dom';
import logoWhite from '@brand/logo_white.png';
import { useAuth } from '../auth/AuthContext';

const NAV_ITEMS: { to: string; label: string; end?: boolean }[] = [
  { to: '/courses', label: 'Courses', end: true },
  { to: '/courses/new', label: 'New course' },
  { to: '/consent', label: 'Consent' },
  { to: '/enroll/upload', label: 'Upload recording' },
  { to: '/enroll/microphone', label: 'Record with microphone' },
  { to: '/profiles', label: 'Voice profiles' },
];

export default function Layout() {
  const { user, signOut } = useAuth();

  return (
    <div className="flex min-h-screen flex-col">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded focus:bg-brand-gold focus:px-3 focus:py-2 focus:text-brand-navy"
      >
        Skip to main content
      </a>
      <header className="bg-brand-navy text-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-4 py-3">
          <div className="flex items-center gap-3">
            <img src={logoWhite} alt="Desert Diamond" className="h-9 w-auto" />
            <span className="font-heading text-lg font-semibold">DDI-Ai Voice Studio</span>
          </div>
          {user && (
            <div className="flex items-center gap-3 text-sm">
              <span className="text-white/80">Signed in as {user.email}</span>
              <button
                type="button"
                onClick={signOut}
                className="rounded border border-white/30 px-3 py-1 text-white hover:bg-white/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold"
              >
                Sign out
              </button>
            </div>
          )}
        </div>
        <nav aria-label="Main" className="border-t border-white/10">
          <ul className="mx-auto flex max-w-6xl flex-wrap gap-1 px-4">
            {NAV_ITEMS.map((item) => (
              <li key={item.to}>
                <NavLink
                  to={item.to}
                  end={item.end}
                  className={({ isActive }) =>
                    [
                      'inline-block border-b-2 px-3 py-3 text-sm font-medium focus-visible:outline-brand-gold',
                      isActive ? 'border-brand-gold text-white' : 'border-transparent text-white/80 hover:text-white',
                    ].join(' ')
                  }
                >
                  {item.label}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
      </header>
      <main id="main" tabIndex={-1} className="mx-auto w-full max-w-6xl flex-1 px-4 py-8 focus:outline-none">
        <Outlet />
      </main>
      <footer className="border-t border-slate-200 bg-white py-4 text-center text-sm text-slate-600">
        DDI-Ai Voice Studio
      </footer>
    </div>
  );
}
