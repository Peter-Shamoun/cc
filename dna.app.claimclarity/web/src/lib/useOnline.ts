import { useSyncExternalStore } from 'react';

const subscribe = (cb: () => void) => {
  window.addEventListener('online', cb);
  window.addEventListener('offline', cb);
  return () => { window.removeEventListener('online', cb); window.removeEventListener('offline', cb); };
};

export function useOnline(): boolean {
  return useSyncExternalStore(subscribe, () => navigator.onLine, () => true);
}

function settledStore(settleMs: number) {
  const listeners = new Set<() => void>();
  let settledOffline = typeof navigator !== 'undefined' && navigator.onLine === false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const publish = (v: boolean) => { if (settledOffline !== v) { settledOffline = v; listeners.forEach((l) => l()); } };
  const onChange = () => {
    clearTimeout(timer);
    if (navigator.onLine) publish(false);
    else timer = setTimeout(() => publish(true), settleMs);
  };
  return {
    subscribe(cb: () => void) {
      if (!listeners.size) { window.addEventListener('online', onChange); window.addEventListener('offline', onChange); }
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
        if (!listeners.size) { clearTimeout(timer); window.removeEventListener('online', onChange); window.removeEventListener('offline', onChange); }
      };
    },
    get: () => { if (!listeners.size) settledOffline = !navigator.onLine; return navigator.onLine || !settledOffline; },
  };
}
const stores = new Map<number, ReturnType<typeof settledStore>>();

export function useSettledOnline(settleMs = 1000): boolean {
  let store = stores.get(settleMs);
  if (!store) { store = settledStore(settleMs); stores.set(settleMs, store); }
  return useSyncExternalStore(store.subscribe, store.get, () => true);
}
