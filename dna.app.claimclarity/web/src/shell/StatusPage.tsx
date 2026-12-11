import type { ReactNode } from 'react';
import { useEffect, useState } from 'react';
import { BrandMark } from '../components/ui';
import { sessionFromEnv, signOut } from '../auth/session';

function StatusPage({ title, children, action, testId }: { title: string; children: ReactNode; action: { label: string; href?: string; onClick?: () => void; disabled?: boolean }; testId: string }) {
  const actionClass = 'mt-6 inline-flex h-9 items-center rounded-lg bg-accent px-4 text-sm font-medium text-accent-fg hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus)] disabled:opacity-60';
  return (
    <div className="flex min-h-dvh flex-col bg-bg font-sans text-fg" data-testid={testId}>
      <header className="flex h-[60px] items-center gap-2.5 px-4 text-[19px] font-bold tracking-[-0.01em]">
        <BrandMark />
        <span className="text-brand-name">ClaimClarity</span>
      </header>
      <main className="flex flex-1 items-center justify-center px-6 pb-[12vh]">
        <div className="w-full max-w-sm">
          <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
          <div className="mt-2 text-sm leading-6 text-fg-muted">{children}</div>
          {action.href ? <a href={action.href} className={actionClass}>{action.label}</a>
            : <button type="button" onClick={action.onClick} disabled={action.disabled} className={actionClass}>{action.label}</button>}
        </div>
      </main>
    </div>
  );
}

const home = () => import.meta.env.BASE_URL || '/';

export function NotFoundPage() {
  useEffect(() => { document.title = 'Page not found · ClaimClarity'; }, []);
  return (
    <StatusPage title="Page not found" testId="not-found" action={{ label: 'Go to ClaimClarity', href: home() }}>
      This link doesn’t go anywhere. It may be mistyped, or the page may have moved.
    </StatusPage>
  );
}

export function SignedOutPage({ expired, failed = false, signInUrl }: { expired: boolean; failed?: boolean; signInUrl?: string }) {
  const [retrying, setRetrying] = useState(false);
  useEffect(() => {
    if (failed) document.title = 'Sign-out incomplete · ClaimClarity';
    else if (expired) document.title = 'Your session expired · ClaimClarity';
    else document.title = 'You’re signed out · ClaimClarity';
  }, [expired, failed]);
  if (failed) return (
    <StatusPage title="Sign-out couldn’t finish" testId="sign-out-failed" action={{
      label: retrying ? 'Signing out…' : 'Try sign-out again', disabled: retrying,
      onClick: () => {
        setRetrying(true);
        const base = (import.meta.env.VITE_ANALYST_BASE as string | undefined)?.replace(/\/$/, '') || '';
        void signOut(base, sessionFromEnv(), { signInUrl: signInUrl || home() });
      },
    }}>
      The server didn’t confirm sign-out. Your session may still be active. Try again when it is available.
    </StatusPage>
  );
  return (
    <StatusPage title={expired ? 'Your session expired' : 'You’re signed out'} testId="signed-out" action={{ label: 'Sign in again', href: signInUrl || home() }}>
      {expired ? 'For your security, you were signed out. Sign in again to continue where you left off.' : 'This browser no longer has access to your chats. Sign in again to get back to them.'}
    </StatusPage>
  );
}

export function SignInPage({ startUrl, next, base = '', nav = (url: string) => window.location.assign(url) }: {
  startUrl: string; next: string; base?: string; nav?: (url: string) => void;
}) {
  const [checking, setChecking] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => { document.title = 'Sign in · ClaimClarity'; }, []);
  const start = async () => {
    setChecking(true);
    setUnavailable(false);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(`${base}/api/health`, { credentials: 'same-origin', cache: 'no-store', signal: controller.signal });
      if (!response.ok || (await response.json() as { status?: string }).status !== 'ok') throw new Error('unavailable');
      nav(`${startUrl}${startUrl.includes('?') ? '&' : '?'}next=${encodeURIComponent(next)}`);
    } catch {
      setUnavailable(true);
    } finally {
      clearTimeout(timer);
      setChecking(false);
    }
  };
  return (
    <StatusPage title="Sign in to ClaimClarity" testId="sign-in"
      action={{ label: checking ? 'Connecting…' : 'Sign in with Microsoft', onClick: () => { void start(); }, disabled: checking }}>
      {unavailable ? <span role="alert">Can’t reach the server. Try signing in again in a moment.</span>
        : 'Use your work account. You’ll be sent to Microsoft to sign in, then brought back here.'}
    </StatusPage>
  );
}

export function ServerUnavailablePage({ onRetry }: { onRetry: () => void }) {
  useEffect(() => { document.title = 'Server unavailable · ClaimClarity'; }, []);
  return (
    <StatusPage title="Can’t reach ClaimClarity" testId="server-unavailable" action={{ label: 'Try again', onClick: onRetry }}>
      The server isn’t responding. Try again in a moment.
    </StatusPage>
  );
}
