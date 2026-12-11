import { DEMO_CAPABILITIES, feedbackReasonsFor } from '../contract/capabilities';
import type { Capabilities, Feedback, FeedbackReason, FeedbackRequest } from '../contract/v1.gen';

export type Vote = 'up' | 'down';
interface AnswerFeedback { messageId: string; vote: Vote | null; reasons?: string[]; detail?: string; at: number }
type Sink = (f: AnswerFeedback) => void | Promise<void>;

const mem = new Map<string, AnswerFeedback>();
let sink: Sink | null = null;

export function setFeedbackSink(s: Sink | null): void { sink = s; }
export function feedbackFor(messageId: string): AnswerFeedback | undefined { return mem.get(messageId); }
export function recordFeedback(f: Omit<AnswerFeedback, 'at'>): AnswerFeedback {
  const prev = mem.get(f.messageId);
  const next: AnswerFeedback = { ...(prev && prev.vote === f.vote ? prev : {}), ...f, at: Date.now() };
  if (next.vote !== 'down') { delete next.reasons; delete next.detail; }
  mem.set(f.messageId, next);
  void Promise.resolve(sink?.(next)).catch(() => undefined);
  return next;
}
export function clearFeedbackForTests(): void { mem.clear(); sink = null; caps = DEMO_CAPABILITIES; }

export function toFeedbackRequest(f: AnswerFeedback): FeedbackRequest | null {
  if (!f.vote) return null;
  const req: FeedbackRequest = { rating: f.vote, reasons: f.reasons ?? [] };
  const comment = f.detail?.trim();
  if (comment) req.comment = comment;
  return req;
}

let caps: Capabilities = DEMO_CAPABILITIES;
export function setFeedbackCapabilities(c: Capabilities): void { caps = c; }
export function feedbackReasons(rating: Vote): FeedbackReason[] { return feedbackReasonsFor(caps, rating); }

export function storedVote(stored: unknown): Vote | null {
  if (stored === 'up' || stored === 'down') return stored;
  const r = (stored as Feedback | undefined)?.rating;
  return r === 'up' || r === 'down' ? r : null;
}

export const maskComment = (n: number) => `-- Patient values hidden: ${n} ${n === 1 ? 'value is' : 'values are'} shown as ?. Not runnable as-is.`;
export function sqlForClipboard(queries: { label: string; sql: string; state?: string; maskedLiterals?: number }[]): string {
  const ok = queries.filter((q) => q.state !== 'error' && q.sql.trim());
  const note = (q: (typeof ok)[number]) => (q.maskedLiterals && q.maskedLiterals > 0 ? `${maskComment(q.maskedLiterals)}\n` : '');
  if (ok.length === 1) return `${note(ok[0])}${ok[0].sql.trim()}`;
  return ok.map((q, i) => `-- ${i + 1}. ${q.label.replace(/\s+/g, ' ')}\n${note(q)}${q.sql.trim().replace(/;?\s*$/, ';')}`).join('\n\n');
}
