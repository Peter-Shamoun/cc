import { NEW_CHAT_KEY, getDraft, setDraft } from '../shell/drafts';

export const BOOT_INPUT_ID = 'claimclarity-boot-input';
let refocus = false;

export function adoptBootDraft(doc: Document = document): void {
  const el = doc.getElementById(BOOT_INPUT_ID);
  if (!(el instanceof HTMLTextAreaElement)) return;
  const coarse = doc.defaultView?.matchMedia?.('(pointer: coarse)').matches ?? false;
  refocus = doc.activeElement === el && (!coarse || el.value.length > 0);
  if (el.value && !getDraft(NEW_CHAT_KEY)) setDraft(NEW_CHAT_KEY, el.value);
  el.value = '';
}

export function restoreBootFocus(doc: Document = document): void {
  if (!refocus) return;
  refocus = false;
  const t = doc.querySelector<HTMLTextAreaElement>('[data-testid="composer"] textarea');
  if (!t) return;
  t.focus();
  t.setSelectionRange(t.value.length, t.value.length);
}
