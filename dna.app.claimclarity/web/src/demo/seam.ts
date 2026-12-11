/** Real implementations behind src/demoSeam.ts; vite aliases demoSeam to this file in mock mode and under vitest. */
import type { AnalystAdapter } from '../adapters/types';
import { MockAnalystAdapter } from './mockAdapter';
export { demoPromptForPath } from './demoPrompts';

export const offlineAdapterFactory: (() => AnalystAdapter) | undefined = () => new MockAnalystAdapter();

/** `?fault=429` makes the first try of each answer come back 429 + Retry-After from the demo API (retry countdown). */
export function demoHttpOptions(): { demoFault?: 'rate_limited' } {
  return new URLSearchParams(window.location.search).get('fault') === '429' ? { demoFault: 'rate_limited' } : {};
}
