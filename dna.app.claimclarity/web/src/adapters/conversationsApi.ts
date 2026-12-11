import type { ID, ISODate, Message } from '../lib/contract';
import { asSession, type AuthSession } from '../auth/session';
import { fetchRetrying, readJsonCapped, ResponseTooLargeError } from '../lib/fetchGuard';

const LIST_MAX_BYTES = 8 * 1024 * 1024;
const DETAIL_MAX_BYTES = 32 * 1024 * 1024;

export interface ConversationSummary { id: ID; title: string; updatedAt: ISODate; messageCount: number; snippet?: string; pinned?: boolean; archived?: boolean }
export type ArchivedFilter = 'include' | 'exclude' | 'only';
interface ConversationUpdate { id: ID; title: string; updatedAt: ISODate; pinned?: boolean; archived?: boolean }
export interface ConversationPage { items: ConversationSummary[]; next?: string }
export interface ConversationDetail { id: ID; title: string; updatedAt: ISODate; messages: Message[] }

export class ConversationsApiError extends Error {
  constructor(readonly status: number, readonly code: string) { super(`conversations ${status} ${code}`); }
}

export class ConversationsApi {
  private readonly auth: AuthSession;
  constructor(private base = '', auth?: string | AuthSession, private fetchImpl: typeof fetch = (...a) => fetch(...a)) {
    this.auth = asSession(auth);
  }

  private async call<T>(method: string, path: string, body?: unknown, maxBytes = LIST_MAX_BYTES): Promise<T> {
    const headers: Record<string, string> = { accept: 'application/json' };
    if (body !== undefined) headers['content-type'] = 'application/json';
    Object.assign(headers, this.auth.headers());
    const res = await fetchRetrying(this.fetchImpl, `${this.base}${path}`, {
      method, headers, credentials: 'same-origin', cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!res.ok) {
      if (res.status === 401) this.auth.onExpired();
      const code = await res.json().then((j: { error?: { code?: string } }) => j?.error?.code ?? 'error', () => 'error');
      throw new ConversationsApiError(res.status, code);
    }
    try { return await readJsonCapped<T>(res, maxBytes); }
    catch (e) { if (e instanceof ResponseTooLargeError) throw new ConversationsApiError(res.status, 'response_too_large'); throw e; }
  }

  list(cursor?: string, archived?: ArchivedFilter) {
    const qs = new URLSearchParams();
    if (cursor) qs.set('cursor', cursor);
    if (archived) qs.set('archived', archived);
    const q = qs.toString();
    return this.call<ConversationPage>('GET', `/api/conversations${q ? `?${q}` : ''}`);
  }
  search(q: string, cursor?: string, archived?: ArchivedFilter) {
    return this.call<ConversationPage>('POST', '/api/conversations/search', archived ? { q, cursor, archived } : { q, cursor });
  }
  async get(id: ID): Promise<ConversationDetail | undefined> {
    try { return await this.call<ConversationDetail>('GET', `/api/conversations/${encodeURIComponent(id)}`, undefined, DETAIL_MAX_BYTES); }
    catch (e) { if (e instanceof ConversationsApiError && e.status === 404) return undefined; throw e; }
  }
  rename(id: ID, title: string) { return this.update(id, { title }); }
  setPinned(id: ID, pinned: boolean) { return this.update(id, { pinned }); }
  setArchived(id: ID, archived: boolean) { return this.update(id, { archived }); }
  update(id: ID, patch: { title?: string; pinned?: boolean; archived?: boolean }) {
    return this.call<ConversationUpdate>('PATCH', `/api/conversations/${encodeURIComponent(id)}`, patch);
  }
  async remove(id: ID): Promise<boolean> {
    try { return (await this.call<{ deleted: boolean }>('DELETE', `/api/conversations/${encodeURIComponent(id)}`)).deleted; }
    catch (e) { if (e instanceof ConversationsApiError && e.status === 404) return false; throw e; }
  }
}
