import type { Part } from '../api/contract';

interface TableRevealOptions {
  minRows: number;
  maxFrames: number;
}

export function createTableReveal(opts: Partial<TableRevealOptions> = {}) {
  const { minRows = 3, maxFrames = 24 } = opts;
  const shown = new Map<string, number>();
  const seen = new Set<string>();
  let total = new Map<string, number>();

  const stepOf = (n: number) => Math.max(1, Math.ceil(n / maxFrames));

  return {
    note(parts: readonly Part[]): boolean {
      for (const p of parts) {
        if (p.type !== 'table' || seen.has(p.id)) continue;
        seen.add(p.id);
        if (p.rows.length > minRows) shown.set(p.id, stepOf(p.rows.length));
      }
      total = new Map(parts.filter((p) => p.type === 'table').map((p) => [p.id, (p as { rows: unknown[] }).rows.length]));
      return shown.size > 0;
    },
    step(): boolean {
      for (const [id, n] of shown) {
        const all = total.get(id) ?? n;
        const next = n + stepOf(all);
        if (next >= all) shown.delete(id);
        else shown.set(id, next);
      }
      return shown.size > 0;
    },
    apply<P extends Part>(parts: P[]): P[] {
      if (shown.size === 0) return parts;
      return parts.map((p) => (p.type === 'table' && shown.has(p.id) ? { ...p, rows: p.rows.slice(0, shown.get(p.id)) } : p));
    },
    finish() { shown.clear(); },
    get active() { return shown.size > 0; },
  };
}

export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}
