import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { AuthBoundary } from './AuthBoundary';
import { SignInPage } from '../shell/StatusPage';
import { clearDrafts, getDraft, NEW_CHAT_KEY, setDraft } from '../shell/drafts';

afterEach(() => { cleanup(); clearDrafts(); vi.restoreAllMocks(); vi.useRealTimers(); });
const customers = ['labcorp', 'brli', 'soniccpl', 'mock'];
const states = ['signed-out', 'unavailable', ...customers];
const identity = (customer: string) => ({ customer: { id: customer, name: customer }, user: { email: `analyst@${customer}.example`, role: 'analyst' } });
const responseFor = (state: string) => state === 'signed-out' ? new Response('{}', { status: 401 })
  : state === 'unavailable' ? new Response('Bad Gateway', { status: 502 })
    : new Response(JSON.stringify(identity(state)), { status: 200 });

function Chat({ customer }: { customer: string }) {
  const [draft, updateDraft] = useState(() => getDraft(NEW_CHAT_KEY));
  return <main><p>{`Chat for ${customer}`}</p><input aria-label="Draft" value={draft} onChange={(event) => {
    setDraft(NEW_CHAT_KEY, event.target.value); updateDraft(event.target.value);
  }} /></main>;
}
const boundary = () => <AuthBoundary base="" startUrl="/api/auth/sign-in">{(me) => <Chat customer={me.customer.id} />}</AuthBoundary>;
async function assertState(state: string) {
  if (state === 'signed-out') await screen.findByTestId('sign-in');
  else if (state === 'unavailable') await screen.findByTestId('server-unavailable');
  else await screen.findByText(`Chat for ${state}`);
  if (!customers.includes(state)) expect(screen.queryByLabelText('Draft')).toBeNull();
}

describe('every ordered pair of auth/availability/account states', () => {
  it.each(states.flatMap((previous) => states.map((following) => [previous, following])))('%s → %s', async (previous, following) => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(responseFor(previous)).mockResolvedValueOnce(responseFor(following));
    render(boundary());
    await assertState(previous);
    if (customers.includes(previous)) fireEvent.change(screen.getByLabelText('Draft'), { target: { value: 'Synthetic private draft' } });
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    await assertState(following);
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    if (customers.includes(following)) expect(screen.getByLabelText('Draft')).toHaveValue(previous === following ? 'Synthetic private draft' : '');
  });
});

it('holds chat behind session verification and ignores a late response from an older check', async () => {
  let resolve!: (response: Response) => void;
  vi.spyOn(globalThis, 'fetch').mockImplementationOnce(async () => new Promise<Response>((done) => { resolve = done; }))
    .mockResolvedValueOnce(responseFor('brli'));
  render(boundary());
  expect(screen.getByRole('status')).toHaveTextContent('Checking your session');
  expect(screen.queryByLabelText('Draft')).toBeNull();
  await act(async () => { window.dispatchEvent(new Event('focus')); });
  await assertState('brli');
  await act(async () => { resolve(responseFor('labcorp')); });
  expect(screen.queryByText('Chat for labcorp')).toBeNull();
});

it.each([403, 500, 502, 503])('treats %i as unavailable without starting a sign-in redirect', async (status) => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response('error', { status })).mockResolvedValueOnce(responseFor('mock'));
  render(boundary());
  await screen.findByTestId('server-unavailable');
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  await assertState('mock');
});

it('recovers from connection refusal when the browser reconnects', async () => {
  vi.spyOn(globalThis, 'fetch').mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValueOnce(responseFor('labcorp'));
  render(boundary());
  await screen.findByTestId('server-unavailable');
  await act(async () => { window.dispatchEvent(new Event('online')); });
  await assertState('labcorp');
});

it.each(['<html>proxy error</html>', '{}', 'null'])('a malformed identity response stays out of chat: %s', async (body) => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response(body));
  render(boundary());
  await assertState('unavailable');
});

it('revalidates a restored history page before displaying its old account', async () => {
  let resolve!: (response: Response) => void;
  vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(responseFor('labcorp'))
    .mockImplementationOnce(async () => new Promise<Response>((done) => { resolve = done; }));
  render(boundary());
  await assertState('labcorp');
  const event = new Event('pageshow');
  Object.defineProperty(event, 'persisted', { value: true });
  await act(async () => { window.dispatchEvent(event); });
  expect(screen.queryByText('Chat for labcorp')).toBeNull();
  await act(async () => { resolve(responseFor('signed-out')); });
  await assertState('signed-out');
});

it('times out session verification instead of leaving the boot screen stuck', async () => {
  vi.useFakeTimers();
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => new Promise((_resolve, reject) => {
    init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
  }));
  render(boundary());
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  expect(screen.getByTestId('server-unavailable')).toBeInTheDocument();
});

it('keeps sign-in local during an outage, then starts the flow after recovery', async () => {
  const nav = vi.fn();
  vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response('Bad Gateway', { status: 502 }))
    .mockResolvedValueOnce(new Response('{"status":"ok"}'));
  render(<SignInPage startUrl="/api/auth/sign-in" next="/" nav={nav} />);
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft' }));
  await screen.findByRole('alert');
  expect(nav).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft' }));
  await act(async () => {});
  expect(nav).toHaveBeenCalledWith('/api/auth/sign-in?next=%2F');
});
