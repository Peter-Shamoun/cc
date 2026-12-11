import type { ChatRequest } from '../api/contract';
import type { ViewMessage } from './useChat';
import { useExpired } from './useExpired';

type Clarification = { clarificationId: string; question: string; expiresAt?: string | null };

export function openClarification(msgs: readonly ViewMessage[]): Clarification | null {
  const last = msgs[msgs.length - 1];
  if (!last || last.role !== 'assistant' || last.streaming || ('interrupted' in last && last.interrupted)) return null;
  for (const p of last.parts) {
    if (p.type === 'clarification' && !p.answered) return p as unknown as Clarification;
  }
  return null;
}

export function useOpenClarification(msgs: readonly ViewMessage[], busy: boolean): Clarification | null {
  const open = busy ? null : openClarification(msgs);
  const expired = useExpired(open?.expiresAt);
  return open && !expired ? open : null;
}

export const composerResume = (c: Clarification, text: string): NonNullable<ChatRequest['resume']> => ({ clarificationId: c.clarificationId, text: text.trim() });
