import type { AnalystAdapter } from './adapters/types';

export const offlineAdapterFactory: (() => AnalystAdapter) | undefined = undefined;

export function demoPromptForPath(_pathname: string, _base?: string): string | undefined {
  return undefined;
}

export function demoHttpOptions(): { demoFault?: 'rate_limited' } {
  return {};
}
