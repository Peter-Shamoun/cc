import { fetchRetrying, readJsonCapped } from '../lib/fetchGuard';
import { CONTRACT_VERSION } from '../api/contract';
import type { Capabilities, FeedbackRating, FeedbackReason } from './v1.gen';

export const DEMO_CAPABILITIES: Capabilities = {
  contractVersion: CONTRACT_VERSION,
  "demo": true,
  "feedbackReasons": [
    {
      "id": "correct",
      "label": "Correct",
      "rating": "up"
    },
    {
      "id": "clear",
      "label": "Easy to understand",
      "rating": "up"
    },
    {
      "id": "fast",
      "label": "Fast",
      "rating": "up"
    },
    {
      "id": "wrong_numbers",
      "label": "Numbers look wrong",
      "rating": "down"
    },
    {
      "id": "wrong_query",
      "label": "Wrong filters or SQL",
      "rating": "down"
    },
    {
      "id": "misunderstood",
      "label": "Misunderstood the question",
      "rating": "down"
    },
    {
      "id": "missing_data",
      "label": "Missing data",
      "rating": "down"
    },
    {
      "id": "too_slow",
      "label": "Too slow",
      "rating": "down"
    },
    {
      "id": "other",
      "label": "Something else",
      "rating": "down"
    }
  ],
  "sqlLiteralMasking": "phi",
  "pinArchive": true
};

export async function loadCapabilities(base = '', fetchImpl: typeof fetch = (...a) => fetch(...a)): Promise<Capabilities> {
  try {
    const res = await fetchRetrying(fetchImpl, `${base}/api/capabilities`, { credentials: 'same-origin', cache: 'no-store', headers: { accept: 'application/json' } }, { maxRetries: 1, maxWaitMs: 5000 });
    if (!res.ok) return DEMO_CAPABILITIES;
    const body = await readJsonCapped<Capabilities>(res, 1024 * 1024);
    return typeof body?.contractVersion === 'string' && typeof body.demo === 'boolean' ? body : DEMO_CAPABILITIES;
  } catch {
    return DEMO_CAPABILITIES;
  }
}

export const feedbackReasonsFor = (c: Capabilities, rating: FeedbackRating): FeedbackReason[] =>
  (c.feedbackReasons ?? []).filter((r) => r.rating === rating);
