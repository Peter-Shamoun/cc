const SKEW_MS = 2000;
let offset = 0;

export function noteServerDate(date: string | null | undefined, localNow = Date.now()): void {
  if (!date) return;
  const at = Date.parse(date);
  if (Number.isNaN(at)) return;
  const d = at - localNow;
  offset = Math.abs(d) > SKEW_MS ? d : 0;
}

export function serverNow(localNow = Date.now()): number { return localNow + offset; }

export function serverSkewMs(): number { return offset; }

export function resetServerClock(): void { offset = 0; }
