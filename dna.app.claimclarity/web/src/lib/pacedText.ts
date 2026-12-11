import { useEffect, useRef, useState } from 'react';

export const DRAIN_MS = 200;
const MIN_RATE = 0.25;
const SNAP = 12;

export function nextReveal(shown: number, target: string, dtMs: number): number {
  const len = target.length;
  if (shown >= len) return len;
  const backlog = len - shown;
  let n = Math.min(len, shown + Math.max(Math.ceil(MIN_RATE * Math.max(dtMs, 1)), Math.ceil((backlog * Math.max(dtMs, 1)) / DRAIN_MS)));
  for (let i = n, end = Math.min(len, n + SNAP); i < end; i++) {
    if (/\s/.test(target[i])) { n = i; break; }
    if (i === end - 1 && end === len) n = len;
  }
  return n;
}

const reduced = () => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const raf: (cb: (t: number) => void) => number = (cb) =>
  typeof requestAnimationFrame === 'function' ? requestAnimationFrame(cb) : (setTimeout(() => cb(performance.now()), 16) as unknown as number);
const caf = (id: number) => (typeof cancelAnimationFrame === 'function' ? cancelAnimationFrame(id) : clearTimeout(id));

export function usePacedText(text: string, streaming: boolean, liveTurn = false): { shown: string; pending: boolean } {
  const [live, setLive] = useState(streaming || liveTurn);
  const [n, setN] = useState(streaming || liveTurn ? 0 : text.length);
  if ((streaming || liveTurn) && !live) setLive(true);
  const off = !live || reduced();
  if ((off && n !== text.length) || n > text.length) setN(text.length);
  const count = off ? text.length : Math.min(n, text.length);
  const behind = count < text.length;

  const latest = useRef(text);
  useEffect(() => { latest.current = text; }, [text]);
  useEffect(() => {
    if (!behind) return;
    let last = performance.now();
    let id = 0;
    const tick = (t: number) => {
      const dt = Math.max(1, t - last);
      last = t;
      setN((cur) => nextReveal(Math.min(cur, latest.current.length), latest.current, dt));
      id = raf(tick);
    };
    id = raf(tick);
    return () => caf(id);
  }, [behind]);

  return { shown: behind ? text.slice(0, count) : text, pending: behind };
}
