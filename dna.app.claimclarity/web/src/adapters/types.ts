import type { AssistantMessage, ID, ISODate, Message, StreamEvent as LegacyStreamEvent, UserMessage } from '../lib/contract';
import type { ChatRequest, StreamEvent as V1StreamEvent } from '../api/contract';

export type AnyStreamEvent = LegacyStreamEvent | V1StreamEvent;

export type ConnectionState = 'live' | 'reconnecting' | 'offline' | 'rate_limited';
export interface ConnectionInfo { retryInMs?: number }

export interface AnalystAdapter {
  readonly name: string;
  streamTurn(input: { conversationId: ID; messages: { id: ID; role: 'user' | 'assistant'; text: string; parentId?: ID; editOf?: ID }[]; signal: AbortSignal; resume?: ChatRequest['resume']; regenerate?: ChatRequest['regenerate']; onConnection?: (state: ConnectionState, info?: ConnectionInfo) => void }): AsyncIterable<AnyStreamEvent>;
  fetchBlob(id: ID): Promise<Blob>;
}

export interface TranscriptStore {
  readonly mode: 'ephemeral' | 'server';
  listConversations(cursor?: string): Promise<{ items: ThreadSummary[]; next?: string }>;
  getConversation(id: ID): Promise<{ id: ID; messages: Message[] } | undefined>;
  appendMessage(conversationId: ID, msg: UserMessage | AssistantMessage, title?: string): Promise<void>;
  truncateAfter(conversationId: ID, messageId: ID): Promise<void>;
  deleteConversation(id: ID): Promise<void>;
  renameConversation(id: ID, title: string): Promise<void>;
  replaceMessages(conversationId: ID, msgs: (UserMessage | AssistantMessage)[]): Promise<void>;
  setPinned?(id: ID, pinned: boolean): Promise<void>;
  setArchived?(id: ID, archived: boolean): Promise<void>;
  search?(query: string, limit?: number): Promise<SearchHit[]>;
}

export interface ThreadSummary { id: ID; title: string; updatedAt: ISODate; pinned?: boolean; archived?: boolean }
export interface SearchHit { id: ID; title: string; updatedAt: ISODate; messageId?: ID; snippet: string; matchStart: number; matchLength: number }
