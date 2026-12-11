import type { Source } from './v1.gen';

export const answerSources = (sources: Source[] | undefined): Source[] =>
  (sources ?? []).filter((s) => s.role === 'answer');

export const sourcesForPart = (sources: Source[] | undefined, partId: string): Source[] =>
  (sources ?? []).filter((s) => s.partIds?.includes(partId));

export const sourcesForStep = (sources: Source[] | undefined, stepId: string): Source[] =>
  (sources ?? []).filter((s) => s.stepIds?.includes(stepId));

export type ExportFormat = 'markdown' | 'json';

export const exportUrl = (conversationId: string, format: ExportFormat = 'markdown', base = ''): string =>
  `${base}/api/conversations/${encodeURIComponent(conversationId)}/export?format=${format}`;

export function exportFilename(contentDisposition: string | null, format: ExportFormat = 'markdown'): string {
  const m = /filename="([^"]+)"/.exec(contentDisposition ?? '');
  return m ? m[1] : `claimclarity_conversation.${format === 'json' ? 'json' : 'md'}`;
}
