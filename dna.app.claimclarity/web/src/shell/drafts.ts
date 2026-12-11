const drafts = new Map<string, string>();
export const NEW_CHAT_KEY = '__new__';
export const getDraft = (key: string) => drafts.get(key) ?? '';
export function setDraft(key: string, text: string) {
  if (text) drafts.set(key, text);
  else drafts.delete(key);
}
export function moveDraft(from: string, to: string) {
  const t = drafts.get(from);
  drafts.delete(from);
  if (t) drafts.set(to, t);
}
export const clearDrafts = () => drafts.clear();
