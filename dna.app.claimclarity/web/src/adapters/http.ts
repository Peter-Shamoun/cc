import { noteServerDate } from '../lib/serverClock';
import { retryAfterOf } from '../lib/fetchGuard';
import type { ErrorPart, StreamEvent } from '../lib/contract';
import { asSession, type AuthSession } from '../auth/session';
import type { HttpError } from '../api/contract';
import type { AnalystAdapter, AnyStreamEvent } from './types';
import { loadCapabilities } from '../contract/capabilities';
import { exportUrl, exportFilename as serverExportFilename, type ExportFormat } from '../contract/sources';
import type { Capabilities, Feedback, FeedbackRequest, SignedInIdentity } from '../contract/v1.gen';
import { sendFeedback } from '../contract/feedback';
import { SseDecoder, readSse } from '../contract/sse';

interface HttpAdapterOptions {
  maxRetries: number;
  retryBaseMs: number;
  stopGraceMs: number;
  offlineWaitMs: number;
  maxRateRetries: number;
  maxRateWaitMs: number;
  idleTimeoutMs: number;
  maxFrameBytes: number;
  demoFault?: 'rate_limited';
}

async function errorCode(res: Response): Promise<string | undefined> {
  try { return ((await res.clone().json()) as { error?: { code?: string } })?.error?.code; } catch { return undefined; }
}

function streamGone(): Error {
  const e = new Error('stream_gone');
  e.name = 'StreamGoneError';
  return e;
}

export { retryAfterMs } from '../lib/fetchGuard';

const abortError = () => new DOMException('aborted', 'AbortError');
const isOffline = () => typeof navigator !== 'undefined' && navigator.onLine === false;

export function networkError(): ErrorPart {
  return isOffline()
    ? { type: 'error', id: 'err-offline', code: 'offline', title: "You're offline", message: 'Check your connection, then retry.', retryable: true }
    : { type: 'error', id: 'err-network', code: 'internal', title: "Can't reach the analyst", message: 'The server did not respond. Try again in a moment.', retryable: true };
}

type Kind = { title: string; message: string; retryable: boolean };
export const HTTP_ERROR_COPY: Record<string, Kind> = {
  auth_expired: { title: 'Session expired', message: 'Sign in again to continue.', retryable: false },
  rate_limited: { title: 'Too many requests', message: 'Wait a moment, then retry.', retryable: true },
  access_denied: { title: 'Not available', message: "You don't have access to this conversation.", retryable: false },
  not_found: { title: 'Not found', message: "That conversation or answer doesn't exist any more. Start a new question.", retryable: false },
  validation: { title: "Couldn't send that", message: 'Check the question and try again.', retryable: false },
  payload_too_large: { title: 'Message too long', message: 'Shorten the message, then send it again.', retryable: false },
  clarification_expired: { title: 'Ask again', message: 'That follow-up question has expired. Ask your question again.', retryable: false },
  conflict: { title: 'Ask again', message: 'This conversation changed in the meantime. Ask your question again.', retryable: false },
  method_not_allowed: { title: 'Not supported', message: "This server doesn't support that action yet.", retryable: false },
  invalid_title: { title: "Couldn't rename", message: 'Use a shorter title without line breaks.', retryable: false },
  stream_gone: { title: 'Answer no longer streaming', message: 'Reload the conversation to see the saved answer.', retryable: false },
  internal: { title: 'Analyst unavailable', message: 'Something went wrong on our side. Try again in a moment.', retryable: true },
};
const BY_STATUS: Record<number, string> = {
  400: 'validation', 401: 'auth_expired', 403: 'access_denied', 404: 'not_found', 405: 'method_not_allowed', 409: 'conflict',
  413: 'payload_too_large', 422: 'validation', 429: 'rate_limited',
};
const MAX_SERVER_MESSAGE = 300;

export async function httpError(res: Response): Promise<ErrorPart> {
  let body: Partial<HttpError['error']> = {};
  try {
    const j = (await res.json()) as Partial<HttpError> | null;
    if (j && typeof j.error === 'object' && j.error) body = j.error;
  } catch { }
  const str = (v: unknown) => (typeof v === 'string' ? v : '');
  const raw = str(body.code);
  const legacy = str(body.legacyCode);
  const code = HTTP_ERROR_COPY[raw] ? raw : HTTP_ERROR_COPY[legacy] ? legacy : BY_STATUS[res.status] ?? (res.status >= 500 || res.status < 400 ? 'internal' : '');
  const serverMsg = str(body.message).trim().slice(0, MAX_SERVER_MESSAGE);
  const base = { type: 'error' as const, id: `err-http-${res.status}` };
  if (!code) {
    return { ...base, code: raw || `http_${res.status}`, title: 'Request not accepted', message: serverMsg || `The analyst rejected the request (${res.status}).`, retryable: false };
  }
  const k = HTTP_ERROR_COPY[code];
  if (code === 'internal') {
    return { ...base, code: raw && !HTTP_ERROR_COPY[raw] ? raw : 'internal', title: k.title, message: `The analyst returned ${res.status}. Try again in a moment.`, retryable: true };
  }
  let message = serverMsg || k.message;
  if (code === 'payload_too_large' && !serverMsg && typeof body.maxBytes === 'number' && body.maxBytes > 0) {
    message = `Shorten the message to under ${Math.max(1, Math.floor(body.maxBytes / 1024))} KB, then send it again.`;
  }
  const retryAfter = retryAfterOf(res) ?? 0;
  return { ...base, code, title: k.title, message, retryable: k.retryable, ...(code === 'rate_limited' && retryAfter > 0 ? { retryAfterMs: retryAfter } : {}) };
}

export class HttpAnalystAdapter implements AnalystAdapter {
  readonly name = 'http';
  constructor(private base = '', auth?: string | AuthSession, opts: Partial<HttpAdapterOptions> = {}) {
    this.auth = asSession(auth);
    this.opts = { maxRetries: 4, retryBaseMs: 500, stopGraceMs: 1500, offlineWaitMs: 45_000, maxRateRetries: 2, maxRateWaitMs: 30_000, idleTimeoutMs: 45_000, maxFrameBytes: 32 * 1024 * 1024, ...opts };
  }
  private readonly opts: HttpAdapterOptions;
  private readonly auth: AuthSession;

  private headers(extra: Record<string, string> = {}): Record<string, string> {
    return { ...extra, ...this.auth.headers() };
  }

  private async fetchAuthenticated(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    const response = await fetch(input, init);
    if (response.status === 401) this.auth.onExpired();
    return response;
  }

  private async stopRun(messageId: string): Promise<void> {
    await fetch(`${this.base}/api/chat/${encodeURIComponent(messageId)}/stop`, { method: 'POST', credentials: 'same-origin', headers: this.headers() }).catch(() => undefined);
  }

  async *streamTurn({ conversationId, messages, signal, resume, regenerate, onConnection }: Parameters<AnalystAdapter['streamTurn']>[0]): AsyncIterable<AnyStreamEvent> {
    const users = messages.filter((m) => m.role === 'user').map(({ id, role, text, parentId, editOf }) => ({ id, role, text, ...(parentId ? { parentId } : {}), ...(editOf ? { editOf } : {}) }));
    let body = JSON.stringify({ conversationId, messages: users, ...(resume ? { resume } : {}), ...(regenerate ? { regenerate } : {}) });
    let regenerateFallback = !!regenerate;
    const wire = new AbortController();
    let graceTimer: ReturnType<typeof setTimeout> | undefined;
    let messageId: string | null = null;
    const onAbort = () => {
      if (!messageId) { wire.abort(); return; }
      void this.stopRun(messageId);
      graceTimer = setTimeout(() => wire.abort(), this.opts.stopGraceMs);
    };
    if (signal.aborted) throw new DOMException('aborted', 'AbortError');
    signal.addEventListener('abort', onAbort, { once: true });
    let lastSeq = -1;
    let retries = 0;
    let backOnline = false;
    let dropped = false;
    let resumeFallback = !!resume;
    let rateRetries = 0;
    let first = true;
    let useGet = true;
    try {
      for (;;) {
        const replay: Record<string, string> = messageId !== null ? { 'last-event-id': `${messageId}:${lastSeq}` } : {};
        if (first && this.opts.demoFault) replay['x-demo-fault'] = this.opts.demoFault;
        first = false;
        let res: Response;
        const viaGet = messageId !== null && useGet;
        try {
          res = viaGet
            ? await fetch(`${this.base}/api/chat/${encodeURIComponent(messageId!)}/stream`, {
              method: 'GET', credentials: 'same-origin', cache: 'no-store',
              headers: this.headers({ accept: 'text/event-stream', ...replay }), signal: wire.signal,
            })
            : await fetch(`${this.base}/api/chat`, {
              method: 'POST',
              credentials: 'same-origin',
              cache: 'no-store',
              headers: this.headers({ 'content-type': 'application/json', accept: 'text/event-stream', ...replay }),
              body,
              signal: wire.signal,
            });
        } catch (e) {
          if (wire.signal.aborted || signal.aborted) throw abortError();
          if (messageId !== null && isOffline()) { onConnection?.('offline'); dropped = true; await this.waitOnline(signal); backOnline = true; continue; }
          if (messageId !== null && backOnline) { backOnline = false; onConnection?.('reconnecting'); dropped = true; await this.backoff(1, signal); continue; }
          if (messageId !== null && retries < this.opts.maxRetries) { onConnection?.('reconnecting'); dropped = true; await this.backoff(++retries, signal); continue; }
          if (messageId !== null) throw e;
          yield { type: 'part', part: networkError() };
          yield { type: 'message.end', messageId: '', finishReason: 'error' };
          return;
        }
        noteServerDate(res.headers.get('date'));
        if (res.status === 409 && resumeFallback && messageId === null) {
          resumeFallback = false;
          body = JSON.stringify({ conversationId, messages: users });
          continue;
        }
        if (res.status === 404 && regenerateFallback && messageId === null) {
          regenerateFallback = false;
          body = JSON.stringify({ conversationId, messages: users });
          continue;
        }
        if (res.status === 429 && messageId === null && rateRetries < this.opts.maxRateRetries) {
          const wait = retryAfterOf(res) ?? this.opts.retryBaseMs * 2 ** rateRetries;
          if (wait <= this.opts.maxRateWaitMs) {
            rateRetries++;
            onConnection?.('rate_limited', { retryInMs: wait });
            dropped = true;
            await this.sleep(wait, signal);
            continue;
          }
        }
        if (viaGet && (res.status === 404 || res.status === 405) && (await errorCode(res)) !== 'stream_gone') {
          useGet = false;
          continue;
        }
        if (!res.ok || !res.body) {
          if (messageId !== null && res.status >= 500 && retries < this.opts.maxRetries) { onConnection?.('reconnecting'); dropped = true; await this.backoff(++retries, signal); continue; }
          if (messageId !== null && res.status === 401) {
            this.auth.onExpired();
            yield { type: 'part', part: await httpError(res) };
            yield { type: 'message.end', messageId, finishReason: 'error' };
            return;
          }
          if (messageId !== null && res.status === 429 && retries < this.opts.maxRetries) {
            const wait = retryAfterOf(res);
            if (wait === null || wait <= this.opts.maxRateWaitMs) {
              onConnection?.('reconnecting');
              dropped = true;
              retries++;
              if (wait === null) await this.backoff(retries, signal); else await this.sleep(wait, signal);
              continue;
            }
          }
          if (messageId !== null && res.status === 404) throw streamGone();
          if (messageId !== null) throw new Error(`replay ${res.status}`);
          if (res.status === 401) this.auth.onExpired();
          yield { type: 'part', part: await httpError(res) };
          yield { type: 'message.end', messageId: '', finishReason: 'error' };
          return;
        }
        try {
          for await (const ev of parseSse(guardBody(res.body, this.opts))) {
            if ((ev as { type: string }).type === 'heartbeat') continue;
            const seq = (ev as { seq?: number }).seq;
            if (typeof seq === 'number') {
              if (seq <= lastSeq) continue;
              lastSeq = seq;
            }
            if (ev.type === 'message.start') messageId = ev.messageId;
            retries = 0;
            backOnline = false;
            if (dropped) { dropped = false; onConnection?.('live'); }
            yield ev;
            if (ev.type === 'message.end') return;
          }
        } catch (e) {
          if (wire.signal.aborted) throw abortError();
          if (e instanceof StreamGuardError && e.reason === 'too_large') {
            yield { type: 'part', part: tooLargeError() };
            yield { type: 'message.end', messageId: messageId ?? '', finishReason: 'error' };
            return;
          }
          if (e instanceof StreamGuardError && messageId === null) {
            yield { type: 'part', part: stalledError() };
            yield { type: 'message.end', messageId: '', finishReason: 'error' };
            return;
          }
          if (messageId === null) throw e;
        }
        if (signal.aborted) throw abortError();
        if (isOffline()) { onConnection?.('offline'); dropped = true; await this.waitOnline(signal); backOnline = true; continue; }
        if (messageId === null || retries >= this.opts.maxRetries) throw new Error('stream dropped');
        onConnection?.('reconnecting');
        dropped = true;
        await this.backoff(++retries, signal);
      }
    } finally {
      clearTimeout(graceTimer);
      signal.removeEventListener('abort', onAbort);
    }
  }

  private waitOnline(signal: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      const done = () => { clearTimeout(t); window.removeEventListener('online', done); signal.removeEventListener('abort', aborted); resolve(); };
      const aborted = () => { clearTimeout(t); window.removeEventListener('online', done); reject(abortError()); };
      const t = setTimeout(() => { window.removeEventListener('online', done); signal.removeEventListener('abort', aborted); reject(new Error('offline')); }, this.opts.offlineWaitMs);
      if (signal.aborted) return aborted();
      window.addEventListener('online', done, { once: true });
      signal.addEventListener('abort', aborted, { once: true });
    });
  }

  private backoff(attempt: number, signal: AbortSignal): Promise<void> {
    const ms = attempt === 1 ? this.opts.retryBaseMs / 2 : this.opts.retryBaseMs * 2 ** (attempt - 1);
    return this.sleep(Math.min(ms, 4000), signal);
  }

  private sleep(ms: number, signal: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      if (signal.aborted) return reject(abortError());
      const t = setTimeout(resolve, ms);
      signal.addEventListener('abort', () => { clearTimeout(t); reject(abortError()); }, { once: true });
    });
  }

  feedback(conversationId: string, messageId: string, req: FeedbackRequest | null): Promise<Feedback | null> {
    return sendFeedback(conversationId, messageId, req, { base: this.base, init: { credentials: 'same-origin', headers: this.headers() },
      fetchImpl: (input, init) => this.fetchAuthenticated(input, init) });
  }
  capabilities(): Promise<Capabilities> {
    return loadCapabilities(this.base);
  }

  async signedInIdentity(): Promise<SignedInIdentity> {
    const res = await this.fetchAuthenticated(`${this.base}/api/me`, { credentials: 'same-origin', cache: 'no-store', headers: this.headers() });
    if (!res.ok) throw new Error(`me ${res.status}`);
    return res.json() as Promise<SignedInIdentity>;
  }

  async exportConversation(id: string, format: ExportFormat): Promise<{ blob: Blob; filename: string }> {
    const res = await this.fetchAuthenticated(exportUrl(id, format, this.base), { credentials: 'same-origin', cache: 'no-store', headers: this.headers() });
    if (!res.ok) throw new Error(`export ${res.status}`);
    return { blob: await res.blob(), filename: serverExportFilename(res.headers.get('content-disposition'), format) };
  }

  async fetchBlob(id: string): Promise<Blob> {
    const res = await this.fetchAuthenticated(`${this.base}/api/download/${encodeURIComponent(id)}`, { credentials: 'same-origin', cache: 'no-store', headers: this.headers() });
    if (!res.ok) throw new Error(`blob ${res.status}`);
    return res.blob();
  }
}

export class StreamGuardError extends Error {
  constructor(readonly reason: 'stalled' | 'too_large') { super(`stream_${reason}`); this.name = 'StreamGuardError'; }
}

function stalledError(): ErrorPart {
  return { type: 'error', id: 'err-stalled', code: 'timeout', title: 'The analyst stopped responding', message: 'No reply arrived for a while. Try again.', retryable: true };
}

function tooLargeError(): ErrorPart {
  return { type: 'error', id: 'err-too-large', code: 'internal', title: 'Answer too large to show', message: 'Ask for fewer rows or a summary instead.', retryable: false };
}

export function guardBody(body: ReadableStream<Uint8Array>, o: Pick<HttpAdapterOptions, 'idleTimeoutMs' | 'maxFrameBytes'>): ReadableStream<Uint8Array> {
  const reader = body.getReader();
  let sinceBreak = 0;
  return new ReadableStream<Uint8Array>({
    async pull(ctrl) {
      let timer: ReturnType<typeof setTimeout> | undefined;
      const idle = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new StreamGuardError('stalled')), o.idleTimeoutMs); });
      try {
        const r = await Promise.race([reader.read(), idle]);
        if (r.done) { ctrl.close(); return; }
        const c = r.value;
        const brk = Math.max(c.lastIndexOf(10), c.lastIndexOf(13));
        sinceBreak = brk === -1 ? sinceBreak + c.byteLength : c.byteLength - brk - 1;
        if (sinceBreak > o.maxFrameBytes) throw new StreamGuardError('too_large');
        ctrl.enqueue(c);
      } catch (e) {
        reader.cancel().catch(() => {});
        ctrl.error(e);
      } finally {
        clearTimeout(timer);
      }
    },
    cancel(reason) { return reader.cancel(reason); },
  });
}

export async function* parseSse(body: ReadableStream<Uint8Array>, decoder = new SseDecoder()): AsyncIterable<StreamEvent> {
  for await (const frame of readSse(body, decoder)) yield frame.event as unknown as StreamEvent;
}
