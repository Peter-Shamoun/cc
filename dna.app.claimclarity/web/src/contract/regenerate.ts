import type { ChatRequest, RegenerateStyle } from '../api/contract';

export const REGENERATE_STYLES: readonly { style: RegenerateStyle; label: string }[] = [
  { style: 'default', label: 'Retry' },
  { style: 'concise', label: 'More concise' },
  { style: 'detailed', label: 'More detailed' },
];

export function regenerateRequest(
  conversationId: string, messageId: string, style: RegenerateStyle = 'default',
): ChatRequest {
  const req: ChatRequest = {
    conversationId, messages: [], regenerate: style === 'default' ? { messageId } : { messageId, style },
  };
  return req;
}
