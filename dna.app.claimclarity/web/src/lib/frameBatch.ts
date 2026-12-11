export function frameBatch(flush: () => void) {
  let cancel: (() => void) | null = null;
  const run = () => { cancel = null; flush(); };
  return {
    schedule() {
      if (cancel) return;
      if (typeof requestAnimationFrame === 'function' && !(typeof document !== 'undefined' && document.hidden)) {
        const id = requestAnimationFrame(run);
        cancel = () => cancelAnimationFrame(id);
      } else {
        const id = setTimeout(run, 16);
        cancel = () => clearTimeout(id);
      }
    },
    now() {
      cancel?.();
      cancel = null;
      flush();
    },
    get pending() { return cancel !== null; },
  };
}
