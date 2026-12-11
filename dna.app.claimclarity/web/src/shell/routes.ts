import { demoPromptForPath } from '../demoSeam';

export type Route =
  | { kind: 'app' }
  | { kind: 'signed-out'; expired: boolean; failed?: boolean }
  | { kind: 'sign-in'; next: string }
  | { kind: 'not-found' };

export const SIGNED_OUT = 'signed-out';
const SIGN_IN = 'sign-in';

export function routeFromLocation(pathname: string, search: string, base = '/'): Route {
  const b = base.endsWith('/') ? base : `${base}/`;
  if (pathname === b || pathname === b.slice(0, -1) || pathname === `${b}index.html`) return { kind: 'app' };
  if (demoPromptForPath(pathname, base) !== undefined) return { kind: 'app' };
  if (pathname === `${b}${SIGNED_OUT}` || pathname === `${b}${SIGNED_OUT}/`) {
    const reason = new URLSearchParams(search).get('reason');
    return { kind: 'signed-out', expired: reason === 'expired', ...(reason === 'sign-out-failed' ? { failed: true } : {}) };
  }
  if (pathname === `${b}${SIGN_IN}` || pathname === `${b}${SIGN_IN}/`) {
    const next = new URLSearchParams(search).get('next') ?? '/';
    return { kind: 'sign-in', next: next.startsWith('/') && !next.startsWith('//') ? next : '/' };
  }
  return { kind: 'not-found' };
}

export function signedOutUrl(base = '/', expired = false): string {
  const b = base.endsWith('/') ? base : `${base}/`;
  return `${b}${SIGNED_OUT}${expired ? '?reason=expired' : ''}`;
}
