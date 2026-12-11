const PREF_KEYS = ['theme', 'palette', 'sidebarCollapsed', 'threadWidth', 'artifactWidth', 'enterToSend'] as const;
type PrefKey = (typeof PREF_KEYS)[number];
const PREFIX = 'claimclarity.pref.';

export function getPref(key: PrefKey): string | null {
  if (!PREF_KEYS.includes(key)) throw new Error(`pref key not allowed: ${key}`);
  try {
    return localStorage.getItem(PREFIX + key);
  } catch {
    return null;
  }
}

export function setPref(key: PrefKey, value: string): void {
  if (!PREF_KEYS.includes(key)) throw new Error(`pref key not allowed: ${key}`);
  if (value.length > 32) throw new Error('pref values are short UI flags only');
  try {
    localStorage.setItem(PREFIX + key, value);
  } catch {
  }
}

export function onPrefChange(key: PrefKey, fn: (value: string | null) => void): () => void {
  if (!PREF_KEYS.includes(key)) throw new Error(`pref key not allowed: ${key}`);
  if (typeof window === 'undefined') return () => {};
  const on = (e: StorageEvent) => {
    if (e.storageArea !== null && e.storageArea !== window.localStorage) return;
    if (e.key === PREFIX + key || e.key === null) fn(e.key === null ? null : e.newValue);
  };
  window.addEventListener('storage', on);
  return () => window.removeEventListener('storage', on);
}
