import { ThemeProvider } from './lib/theme';
import { AppShell } from './shell/AppShell';
import { NotFoundPage, SignedOutPage, SignInPage } from './shell/StatusPage';
import { routeFromLocation } from './shell/routes';
import { AuthBoundary } from './auth/AuthBoundary';

export default function App() {
  const route = typeof window === 'undefined' ? { kind: 'app' as const } : routeFromLocation(window.location.pathname, window.location.search, import.meta.env.BASE_URL);
  const apiBase = (import.meta.env.VITE_ANALYST_BASE as string | undefined)?.replace(/\/$/, '') || '';
  const startUrl = (import.meta.env.VITE_SIGN_IN_START_URL as string | undefined) || '/api/auth/sign-in';
  return (
    <ThemeProvider>
      {route.kind === 'signed-out' ? <SignedOutPage expired={route.expired} failed={route.failed} signInUrl={(import.meta.env.VITE_SIGN_IN_URL as string | undefined) || undefined} />
        : route.kind === 'sign-in' ? <SignInPage startUrl={startUrl} next={route.next} base={apiBase} />
        : route.kind === 'not-found' ? <NotFoundPage />
        : import.meta.env.VITE_AUTH === 'cookie'
          ? <AuthBoundary base={apiBase} startUrl={startUrl}>{(identity) => <AppShell identity={identity} />}</AuthBoundary>
          : <AppShell />}
    </ThemeProvider>
  );
}
