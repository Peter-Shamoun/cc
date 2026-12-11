import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { SignedInIdentity } from '../contract/v1.gen';
import { ServerUnavailablePage, SignInPage } from '../shell/StatusPage';
import { clearDrafts } from '../shell/drafts';

type AuthState =
  | { kind: 'checking' }
  | { kind: 'signed-in'; identity: SignedInIdentity }
  | { kind: 'signed-out' }
  | { kind: 'unavailable' };

async function readAuthState(base: string, signal: AbortSignal, fetchImpl: typeof fetch = fetch): Promise<AuthState> {
  try {
    const response = await fetchImpl(`${base}/api/me`, { credentials: 'same-origin', cache: 'no-store', signal });
    if (response.status === 401) return { kind: 'signed-out' };
    if (!response.ok) return { kind: 'unavailable' };
    const identity = await response.json() as SignedInIdentity;
    if (typeof identity?.customer?.id !== 'string' || typeof identity?.customer?.name !== 'string'
      || (identity?.user?.email !== null && typeof identity?.user?.email !== 'string') || typeof identity?.user?.role !== 'string') {
      return { kind: 'unavailable' };
    }
    return { kind: 'signed-in', identity };
  } catch {
    return { kind: 'unavailable' };
  }
}

export function AuthBoundary({ base, startUrl, children }: {
  base: string; startUrl: string; children: (identity: SignedInIdentity) => ReactNode;
}) {
  const [state, setState] = useState<AuthState>({ kind: 'checking' });
  const [attempt, setAttempt] = useState(0);
  const lastIdentity = useRef<string | null>(null);
  useEffect(() => {
    let disposed = false;
    let pending: AbortController | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const check = async () => {
      pending?.abort();
      clearTimeout(timer);
      const controller = new AbortController();
      pending = controller;
      timer = setTimeout(() => controller.abort(), 8000);
      const result = await readAuthState(base, controller.signal);
      if (!disposed && pending === controller) {
        clearTimeout(timer);
        if (result.kind === 'signed-in') {
          const identityKey = `${result.identity.customer.id}:${result.identity.user.email}`;
          if (lastIdentity.current !== null && lastIdentity.current !== identityKey) clearDrafts();
          lastIdentity.current = identityKey;
        } else if (result.kind === 'signed-out') {
          clearDrafts();
          lastIdentity.current = null;
        }
        setState(result);
      }
    };
    const onVisible = () => { if (document.visibilityState === 'visible') void check(); };
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) {
        setState({ kind: 'checking' });
        void check();
      }
    };
    void check();
    window.addEventListener('focus', onVisible);
    window.addEventListener('online', onVisible);
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('pageshow', onPageShow);
    return () => {
      disposed = true;
      pending?.abort();
      clearTimeout(timer);
      window.removeEventListener('focus', onVisible);
      window.removeEventListener('online', onVisible);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('pageshow', onPageShow);
    };
  }, [base, attempt]);

  if (state.kind === 'checking') return <main className="flex min-h-dvh items-center justify-center bg-bg text-fg-muted" role="status">Checking your session…</main>;
  if (state.kind === 'unavailable') return <ServerUnavailablePage onRetry={() => { setState({ kind: 'checking' }); setAttempt((value) => value + 1); }} />;
  if (state.kind === 'signed-out') return <SignInPage startUrl={startUrl} next={window.location.pathname} base={base} />;
  return <div className="contents" key={`${state.identity.customer.id}:${state.identity.user.email}`}>{children(state.identity)}</div>;
}
