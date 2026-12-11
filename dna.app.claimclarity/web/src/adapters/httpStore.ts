import type { AssistantMessage, ID, ISODate, Message, UserMessage } from '../lib/contract';
import type { AuthSession } from '../auth/session';
import type { SearchHit, ThreadSummary, TranscriptStore } from './types';
import { ConversationsApi, ConversationsApiError } from './conversationsApi';
import { shortTitle } from '../shell/title';
import { newAssistantViewV1, reduceV1, type FinishReason, type StreamEvent } from '../api/contract';

export function hydrate(m: Message): Message {
  const raw = (m as { steps?: unknown }).steps;
  if (m.role !== 'assistant' || !Array.isArray(raw) || raw.length === 0 || !raw.every((e) => e && typeof e === 'object' && 'type' in e)) return m;
  let v = newAssistantViewV1(m.id);
  for (const ev of raw as StreamEvent[]) v = reduceV1(v, ev);
  const finishReason = ((m as { finishReason?: FinishReason }).finishReason ?? 'stop') as FinishReason;
  v = reduceV1(v, { type: 'message.end', messageId: m.id, finishReason, usage: (m as { usage?: never }).usage ?? { queries: 0, elapsedMs: 0 } } as StreamEvent);
  const esc = (raw as { type: string }[]).filter((e) => e.type === 'escalation');
  return { ...m, steps: v.steps, escalations: v.escalations.length ? v.escalations : esc } as unknown as Message;
}

const SERVER_DEFAULT_TITLE = 'New analysis';
const TITLE_FETCH = { limit: 12, concurrency: 4, waitMs: 1500 };

export class HttpTranscriptStore implements TranscriptStore {
  readonly mode = 'server' as const;
  private api: ConversationsApi;
  private titles = new Map<ID, string>();
  private pending = new Map<ID, ThreadSummary>();
  private known = new Set<ID>();
  lastError: ConversationsApiError | null = null;
  setPinned?: (id: ID, pinned: boolean) => Promise<void>;
  setArchived?: (id: ID, archived: boolean) => Promise<void>;
  private pinArchive = false;

  enablePinArchive(on: boolean) {
    this.pinArchive = on;
    if (on) {
      this.setPinned = async (id, pinned) => { await this.api.setPinned(id, pinned); };
      this.setArchived = async (id, archived) => { await this.api.setArchived(id, archived); };
    } else {
      delete this.setPinned;
      delete this.setArchived;
    }
  }

  constructor(base = '', auth?: string | AuthSession, fetchImpl?: typeof fetch) {
    this.api = new ConversationsApi(base, auth, fetchImpl);
  }

  private title(id: ID, server: string) {
    return server === SERVER_DEFAULT_TITLE ? this.titles.get(id) ?? server : server;
  }

  async listConversations(cursor?: string): Promise<{ items: ThreadSummary[]; next?: string }> {
    let page: Awaited<ReturnType<ConversationsApi['list']>> = { items: [] };
    try {
      if (this.pinArchive) {
        const [main, archived] = await Promise.all([this.api.list(cursor, 'exclude'), cursor ? undefined : this.api.list(undefined, 'only')]);
        page = { items: [...main.items, ...(archived?.items ?? [])], next: main.next };
      } else page = await this.api.list(cursor);
      this.lastError = null;
    } catch (e) { if (!(e instanceof ConversationsApiError)) throw e; this.lastError = e; }
    await this.deriveTitles(page.items.filter((c) => c.title === SERVER_DEFAULT_TITLE).map((c) => c.id));
    const items: ThreadSummary[] = page.items.map((c) => ({
      id: c.id, title: this.title(c.id, c.title), updatedAt: c.updatedAt,
      ...(this.pinArchive ? { pinned: !!c.pinned, archived: !!c.archived } : {}),
    }));
    for (const id of items.map((i) => i.id)) { this.pending.delete(id); this.known.add(id); }
    if (!cursor) items.unshift(...[...this.pending.values()].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt)));
    return { items, next: page.next };
  }

  private deriving = new Map<ID, Promise<void>>();
  private deriveTitles(ids: ID[]): Promise<void> {
    const todo = ids.filter((id) => !this.titles.has(id)).slice(0, TITLE_FETCH.limit);
    if (!todo.length) return Promise.resolve();
    const one = (id: ID) => {
      let p = this.deriving.get(id);
      if (!p) {
        p = this.api.get(id).then((c) => { if (c) this.learnTitle(id, c.messages); }, () => undefined).finally(() => this.deriving.delete(id));
        this.deriving.set(id, p);
      }
      return p;
    };
    const queue = [...todo];
    const worker = async () => { for (let id = queue.shift(); id; id = queue.shift()) await one(id); };
    const all = Promise.all(Array.from({ length: Math.min(TITLE_FETCH.concurrency, todo.length) }, worker)).then(() => undefined);
    return Promise.race([all, new Promise<void>((r) => setTimeout(r, TITLE_FETCH.waitMs))]);
  }

  private learnTitle(id: ID, messages: Message[]) {
    const first = messages.find((m) => m.role === 'user') as UserMessage | undefined;
    if (first?.text && !this.titles.has(id)) this.titles.set(id, shortTitle(first.text));
  }

  async getConversation(id: ID): Promise<{ id: ID; messages: Message[] } | undefined> {
    const c = await this.api.get(id);
    if (c) this.known.add(id);
    if (c) this.learnTitle(id, c.messages);
    return c ? { id: c.id, messages: c.messages.map(hydrate) } : undefined;
  }

  async appendMessage(conversationId: ID, _msg: UserMessage | AssistantMessage, title?: string): Promise<void> {
    if (title && !this.titles.has(conversationId)) this.titles.set(conversationId, title);
    if (_msg.role === 'user' && !this.pending.has(conversationId) && !this.known.has(conversationId)) {
      this.pending.set(conversationId, { id: conversationId, title: title ?? SERVER_DEFAULT_TITLE, updatedAt: new Date().toISOString() as ISODate });
    }
  }

  async truncateAfter(): Promise<void> {}
  async replaceMessages(): Promise<void> {}

  async deleteConversation(id: ID): Promise<void> {
    this.pending.delete(id);
    this.titles.delete(id);
    this.known.delete(id);
    await this.api.remove(id);
  }

  async renameConversation(id: ID, title: string): Promise<void> {
    const t = title.trim();
    if (!t) return;
    this.titles.set(id, t);
    await this.api.rename(id, t);
  }

  async search(query: string, limit = 30): Promise<SearchHit[]> {
    const q = query.trim();
    if (!q) return [];
    const page = await this.api.search(q);
    const lq = q.toLowerCase();
    return page.items.slice(0, limit).map((c) => {
      const title = this.title(c.id, c.title);
      const snippet = c.snippet ?? title;
      const at = snippet.toLowerCase().indexOf(lq);
      return { id: c.id, title, updatedAt: c.updatedAt, snippet, matchStart: Math.max(0, at), matchLength: at >= 0 ? q.length : 0 };
    });
  }
}
