import { useEffect, useState } from 'react';
import { serverNow } from './serverClock';

export function useExpired(expiresAt?: string | null): boolean {
  const at = expiresAt ? Date.parse(expiresAt) : NaN;
  const [passed, setPassed] = useState<number | null>(() => (Number.isFinite(at) && at <= serverNow() ? at : null));
  useEffect(() => {
    if (!Number.isFinite(at)) return;
    const t = setTimeout(() => setPassed(at), Math.min(Math.max(0, at - serverNow()), 2 ** 31 - 1));
    return () => clearTimeout(t);
  }, [at]);
  return Number.isFinite(at) && passed === at;
}
