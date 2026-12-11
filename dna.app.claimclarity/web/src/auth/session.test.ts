import { afterEach, describe, expect, it, vi } from 'vitest';
import { asSession, cookieSession, CSRF_HEADER, demoTokenSession, noSession, resetSignOutState, sessionFromEnv, signOut } from './session';
import { ConversationsApi } from '../adapters/conversationsApi';
import { HttpAnalystAdapter } from '../adapters/http';

afterEach(() => { resetSignOutState(); vi.restoreAllMocks(); vi.useRealTimers(); });

function fakeFetch(status = 200, body: unknown = { items: [] }) {
  const calls: { url: string; init: RequestInit }[] = [];
  const impl = vi.fn(async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
  }) as unknown as typeof fetch;
  return { calls, impl };
}

describe('sessionFromEnv', () => {
  it('picks cookie, demo token or none', () => {
    expect(sessionFromEnv({ VITE_AUTH: 'cookie' }).kind).toBe('cookie');
    expect(sessionFromEnv({ VITE_ANALYST_DEMO_TOKEN: 'demo:labcorp:analyst@labcorp.example' }).kind).toBe('demo-token');
    expect(sessionFromEnv({}).kind).toBe('none');
  });
  it('refuses a non-demo token instead of shipping it in the bundle', () => {
    expect(() => sessionFromEnv({ VITE_ANALYST_DEMO_TOKEN: 'eyJhbGciOiJSUzI1NiJ9.real.jwt' })).toThrow(/demo token/);
  });
});

describe('sessions', () => {
  it('demo token -> bearer header; cookie -> CSRF header and no Authorization', () => {
    expect(demoTokenSession('demo:a_b:u').headers()).toEqual({ authorization: 'Bearer demo:a_b:u' });
    expect(cookieSession().headers()).toEqual({ [CSRF_HEADER]: '1' });
    expect(noSession.headers()).toEqual({});
    expect(asSession('demo:a_b:u').kind).toBe('demo-token');
    expect(asSession(undefined)).toBe(noSession);
  });
  it('cookie onExpired navigates to sign-in once, with only the pathname as next', () => {
    const nav = vi.fn();
    window.history.replaceState(null, '', '/c/abc?q=secret#frag');
    const s = cookieSession('/signin', nav);
    s.onExpired();
    s.onExpired();
    expect(nav).toHaveBeenCalledTimes(1);
    expect(nav).toHaveBeenCalledWith('/signin?next=%2Fc%2Fabc');
    window.history.replaceState(null, '', '/');
  });
});

describe('adapters use the session', () => {
  it('ConversationsApi sends session headers and reports 401', async () => {
    const f = fakeFetch(401, { error: { code: 'auth_expired', message: 'x' } });
    const onExpired = vi.fn();
    const api = new ConversationsApi('', { kind: 'cookie', headers: () => ({ [CSRF_HEADER]: '1' }), onExpired }, f.impl);
    await expect(api.list()).rejects.toThrow();
    const h = f.calls[0].init.headers as Record<string, string>;
    expect(h[CSRF_HEADER]).toBe('1');
    expect(h.authorization).toBeUndefined();
    expect(f.calls[0].url).not.toMatch(/token|session/i);
    expect(onExpired).toHaveBeenCalledTimes(1);
  });
  it('HttpAnalystAdapter reports a 401 before the answer starts', async () => {
    const onExpired = vi.fn();
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ error: { code: 'auth_expired', message: 'x' } }), { status: 401 }));
    const a = new HttpAnalystAdapter('', { kind: 'cookie', headers: () => ({ [CSRF_HEADER]: '1' }), onExpired }, { maxRetries: 0 });
    const out: unknown[] = [];
    for await (const e of a.streamTurn({ conversationId: 'c', signal: new AbortController().signal, messages: [{ id: 'u', role: 'user', text: 'q' }] } as never)) out.push(e);
    expect(onExpired).toHaveBeenCalledTimes(1);
    const init = spy.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>)[CSRF_HEADER]).toBe('1');
    expect(init.credentials).toBe('same-origin');
    spy.mockRestore();
  });
  it.each(['identity', 'export', 'download', 'feedback'])('%s reports 401 consistently', async (operation) => {
    const onExpired = vi.fn();
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}', { status: 401 }));
    const adapter = new HttpAnalystAdapter('', { kind: 'cookie', headers: () => ({ [CSRF_HEADER]: '1' }), onExpired });
    const result = operation === 'identity' ? adapter.signedInIdentity()
      : operation === 'export' ? adapter.exportConversation('c_synthetic', 'markdown')
        : operation === 'download' ? adapter.fetchBlob('f_synthetic') : adapter.feedback('c_synthetic', 'm_synthetic', null);
    await expect(result).rejects.toThrow();
    expect(onExpired).toHaveBeenCalledTimes(1);
  });
  it('a proxy failure does not report identity expiry', async () => {
    const onExpired = vi.fn();
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('Bad Gateway', { status: 502 }));
    const adapter = new HttpAnalystAdapter('', { kind: 'cookie', headers: () => ({}), onExpired });
    await expect(adapter.signedInIdentity()).rejects.toThrow('me 502');
    expect(onExpired).not.toHaveBeenCalled();
  });
});

describe('signOut', () => {
  it('POSTs with the session headers (CSRF for cookie), then navigates to sign-in', async () => {
    const calls: { url: string; init: RequestInit }[] = [];
    const fetchImpl = vi.fn(async (url: string, init: RequestInit) => { calls.push({ url, init }); return new Response(null, { status: 204 }); }) as unknown as typeof fetch;
    const nav = vi.fn();
    expect(await signOut('', cookieSession('/signin'), { signInUrl: '/signin', fetchImpl, nav })).toBe(true);
    expect(calls[0].url).toBe('/api/auth/sign-out');
    expect(calls[0].init).toMatchObject({ method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: { [CSRF_HEADER]: '1' } });
    expect(nav).toHaveBeenCalledWith('/signin');
  });
  it('still leaves when the request fails, and never puts anything in the URL', async () => {
    const nav = vi.fn();
    const fetchImpl = vi.fn(async () => { throw new TypeError('offline'); }) as unknown as typeof fetch;
    expect(await signOut('', demoTokenSession('demo:a_b:u'), { fetchImpl, nav })).toBe(false);
    expect(nav).toHaveBeenCalledWith('/signed-out?reason=sign-out-failed');
  });
  it('coalesces double-clicks and ignores a stale 401 while sign-out is pending', async () => {
    let finish!: (response: Response) => void;
    const fetchImpl = vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; })) as unknown as typeof fetch;
    const expiredNav = vi.fn();
    const nav = vi.fn();
    const session = cookieSession('/signin', expiredNav);
    const first = signOut('', session, { fetchImpl, nav, signInUrl: '/signin' });
    const second = signOut('', session, { fetchImpl, nav, signInUrl: '/signin' });
    session.onExpired();
    expect(expiredNav).not.toHaveBeenCalled();
    finish(new Response(null, { status: 204 }));
    expect(await first).toBe(true);
    expect(await second).toBe(true);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(nav).toHaveBeenCalledTimes(1);
  });
  it.each([403, 500, 502, 503])('a %i leaves for the sign-out retry page', async (status) => {
    const nav = vi.fn();
    expect(await signOut('', cookieSession(), { fetchImpl: async () => new Response(null, { status }), nav })).toBe(false);
    expect(nav).toHaveBeenCalledWith('/signed-out?reason=sign-out-failed');
  });
  it('bounds an unresponsive sign-out and shows recovery', async () => {
    vi.useFakeTimers();
    const nav = vi.fn();
    const fetchImpl: typeof fetch = async (_input, init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    });
    const pending = signOut('', cookieSession(), { fetchImpl, nav });
    await vi.advanceTimersByTimeAsync(8000);
    expect(await pending).toBe(false);
    expect(nav).toHaveBeenCalledWith('/signed-out?reason=sign-out-failed');
  });
});
