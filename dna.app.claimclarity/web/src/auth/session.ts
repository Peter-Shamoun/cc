import { clearDrafts } from '../shell/drafts';

type AuthKind = 'none' | 'demo-token' | 'cookie';

export interface AuthSession {
  readonly kind: AuthKind;
  headers(): Record<string, string>;
  onExpired(): void;
}

export const CSRF_HEADER = 'x-claimclarity-csrf';
const DEMO_TOKEN = /^demo:[a-z0-9_]{2,40}:[A-Za-z0-9_.@+-]{1,80}$/;

function once(fn: () => void): () => void {
  let done = false;
  return () => { if (!done) { done = true; fn(); } };
}

export const noSession: AuthSession = { kind: 'none', headers: () => ({}), onExpired: () => {} };

export function demoTokenSession(token: string, onExpired: () => void = () => {}): AuthSession {
  return { kind: 'demo-token', headers: () => ({ authorization: `Bearer ${token}` }), onExpired: once(onExpired) };
}

export const AUTH_CHANNEL = 'claimclarity-auth';
export const SIGNED_OUT = 'signed-out';
export const SIGN_OUT_FAILED = 'sign-out-failed';
let signOutListener: { channel: BroadcastChannel; fns: Set<(failed: boolean) => void> } | null = null;
let signingOut = false;
let signOutInFlight: Promise<boolean> | null = null;

export const pageHooks = { reload: () => window.location.reload() };
let leftSignedOut = false;
let bfcacheGuard = false;

function onPageShow(e: PageTransitionEvent | Event) {
  if ((e as PageTransitionEvent).persisted && leftSignedOut) pageHooks.reload();
}

export function leaveSignedOut(nav: (url: string) => void, url: string): void {
  leftSignedOut = true;
  clearDrafts();
  if (!bfcacheGuard && typeof window !== 'undefined') { bfcacheGuard = true; window.addEventListener('pageshow', onPageShow); }
  try { document.getElementById('root')?.replaceChildren(); } catch { }
  nav(url);
}

export function resetSignOutState(): void {
  signingOut = false; signOutInFlight = null; signOutListener?.channel.close(); signOutListener = null;
  leftSignedOut = false; if (bfcacheGuard) { window.removeEventListener('pageshow', onPageShow); bfcacheGuard = false; }
}

export function onSignedOutElsewhere(fn: (failed: boolean) => void): () => void {
  if (typeof BroadcastChannel === 'undefined') return () => {};
  if (!signOutListener) {
    const channel = new BroadcastChannel(AUTH_CHANNEL);
    const fns = new Set<(failed: boolean) => void>();
    channel.onmessage = (e: MessageEvent) => {
      if ((e.data === SIGNED_OUT || e.data === SIGN_OUT_FAILED) && !signingOut) fns.forEach((f) => f(e.data === SIGN_OUT_FAILED));
    };
    signOutListener = { channel, fns };
  }
  const l = signOutListener;
  l.fns.add(fn);
  return () => {
    l.fns.delete(fn);
    if (!l.fns.size && signOutListener === l) { l.channel.close(); signOutListener = null; }
  };
}

function announceSignOut(ok: boolean): void {
  signingOut = true;
  if (typeof BroadcastChannel === 'undefined') return;
  try { const c = new BroadcastChannel(AUTH_CHANNEL); c.postMessage(ok ? SIGNED_OUT : SIGN_OUT_FAILED); c.close(); } catch { }
}

const signOutFailureUrl = () => `${import.meta.env.BASE_URL || '/'}signed-out?reason=sign-out-failed`;

export function cookieSession(signInUrl?: string, nav: (url: string) => void = (u) => window.location.assign(u)): AuthSession {
  const toSignIn = () => (signInUrl ? `${signInUrl}${signInUrl.includes('?') ? '&' : '?'}next=${encodeURIComponent(window.location.pathname)}` : null);
  let leaving = false;
  const leave = (url: string) => { if (!leaving) { leaving = true; leaveSignedOut(nav, url); } };
  onSignedOutElsewhere((failed) => leave(failed ? signOutFailureUrl() : toSignIn() ?? window.location.pathname));
  return {
    kind: 'cookie',
    headers: () => ({ [CSRF_HEADER]: '1' }),
    onExpired: () => {
      if (!signingOut) leave(toSignIn() ?? `${import.meta.env.BASE_URL || '/'}signed-out?reason=expired`);
    },
  };
}

export function asSession(auth: string | AuthSession | undefined): AuthSession {
  if (auth === undefined || auth === '') return noSession;
  return typeof auth === 'string' ? demoTokenSession(auth) : auth;
}

interface AuthEnv { VITE_AUTH?: string; VITE_ANALYST_DEMO_TOKEN?: string; VITE_SIGN_IN_URL?: string }

export function sessionFromEnv(env: AuthEnv = import.meta.env as AuthEnv): AuthSession {
  if (env.VITE_AUTH === 'cookie') return cookieSession(env.VITE_SIGN_IN_URL || undefined);
  const token = env.VITE_ANALYST_DEMO_TOKEN;
  if (!token) return noSession;
  if (!DEMO_TOKEN.test(token)) throw new Error('VITE_ANALYST_DEMO_TOKEN must be a demo token (demo:<customer>:<user>)');
  return demoTokenSession(token);
}

export function signOut(
  base: string,
  session: AuthSession,
  opts: { signInUrl?: string; fetchImpl?: typeof fetch; nav?: (url: string) => void } = {},
): Promise<boolean> {
  if (signOutInFlight) return signOutInFlight;
  signingOut = true;
  const { fetchImpl = fetch, nav = (u: string) => window.location.assign(u) } = opts;
  signOutInFlight = (async () => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    let ok = false;
    try {
      const res = await fetchImpl(`${base}/api/auth/sign-out`, { method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: session.headers(), signal: controller.signal });
      ok = res.status === 204;
    } catch {
    } finally {
      clearTimeout(timer);
    }
    announceSignOut(ok);
    leaveSignedOut(nav, ok ? opts.signInUrl || window.location.pathname : signOutFailureUrl());
    return ok;
  })().finally(() => { signOutInFlight = null; });
  return signOutInFlight;
}
