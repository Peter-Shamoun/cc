import { fetchRetrying } from '../lib/fetchGuard';
import type { Feedback, FeedbackRequest } from './v1.gen';

export const MAX_FEEDBACK_COMMENT = 1000;

export const feedbackUrl = (conversationId: string, messageId: string, base = ''): string =>
  `${base}/api/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/feedback`;

export function feedbackBody(req: FeedbackRequest): FeedbackRequest {
  const comment = req.comment?.trim();
  if (comment && comment.length > MAX_FEEDBACK_COMMENT) throw new RangeError('comment too long');
  const out: FeedbackRequest = { rating: req.rating, reasons: [...new Set(req.reasons ?? [])] };
  if (comment) out.comment = comment;
  return out;
}

export async function sendFeedback(
  conversationId: string, messageId: string, req: FeedbackRequest | null,
  { base = '', init = {}, fetchImpl = (...a: Parameters<typeof fetch>) => fetch(...a) }:
    { base?: string; init?: RequestInit; fetchImpl?: typeof fetch } = {},
): Promise<Feedback | null> {
  const headers = { ...(init.headers as Record<string, string> | undefined), 'Content-Type': 'application/json' };
  const res = await fetchRetrying(fetchImpl, feedbackUrl(conversationId, messageId, base), req
    ? { ...init, method: 'PUT', headers, body: JSON.stringify(feedbackBody(req)) }
    : { ...init, method: 'DELETE', headers });
  if (!res.ok) throw new Error(`feedback failed: ${res.status}`);
  return req ? ((await res.json()) as Feedback) : null;
}
