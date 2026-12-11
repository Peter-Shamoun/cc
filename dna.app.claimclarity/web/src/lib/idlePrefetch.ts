type Idle = (cb: () => void) => unknown;
type Conn = { saveData?: boolean; effectiveType?: string } | undefined;

const browserIdle: Idle = (cb) =>
  typeof window !== 'undefined' && 'requestIdleCallback' in window ? window.requestIdleCallback(cb, { timeout: 3000 }) : setTimeout(cb, 1500);

export function shouldPrefetch(conn: Conn): boolean {
  if (!conn) return true;
  return !conn.saveData && !/(^|-)2g$/.test(conn.effectiveType ?? '');
}

export function scheduleIdlePrefetch(tasks: (() => Promise<unknown>)[], { idle = browserIdle, conn }: { idle?: Idle; conn?: Conn } = {}): void {
  const list = shouldPrefetch(conn) ? tasks : tasks.slice(0, 1);
  const next = (i: number) => {
    if (i >= list.length) return;
    idle(() => { list[i]().catch(() => undefined).finally(() => next(i + 1)); });
  };
  next(0);
}
