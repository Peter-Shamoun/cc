import { useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from 'react';
import clsx from 'clsx';
import { Check, Copy } from 'lucide-react';
import { copyText } from '../lib/csv';

export function IconButton({ label, className, children, tip, tipAt, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { label: string; children: ReactNode; tip?: boolean | string; tipAt?: 'right' | 'end' }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={tip ? undefined : label}
      data-tip={tip ? (typeof tip === 'string' ? tip : label) : undefined}
      className={clsx('inline-flex h-8 w-8 items-center justify-center rounded-lg text-fg-muted hover:bg-hover hover:text-fg transition-colors disabled:opacity-40', tip && 'claimclarity-tip', tip && tipAt && `claimclarity-tip-${tipAt}`, className)}
      {...rest}
    >
      {children}
    </button>
  );
}

export function BrandMark() {
  return <img src="/xifin-icon.png" alt="" aria-hidden className="h-10 w-10 shrink-0 rounded-full" />;
}

export const COPIED_MS = 2000;

export function CopyButton({ text, label = 'Copy', withText = false, className, tip }: { text: string | (() => string); label?: string; withText?: boolean; className?: string; tip?: boolean }) {
  const [state, setState] = useState<'idle' | 'done' | 'failed'>('idle');
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const onClick = async () => {
    const ok = await copyText(typeof text === 'function' ? text() : text);
    setState(ok ? 'done' : 'failed');
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState('idle'), COPIED_MS);
  };
  const now = state === 'done' ? 'Copied' : state === 'failed' ? "Couldn't copy" : label;
  const icon = state === 'done' ? <Check size={withText ? 14 : 16} /> : <Copy size={withText ? 14 : 16} />;
  const live = <span className="sr-only" aria-live="polite" data-testid="copy-status">{state === 'idle' ? '' : now}</span>;
  if (withText)
    return (
      <button type="button" onClick={onClick} aria-label={now} data-state={state} className={clsx('inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-fg-muted hover:bg-hover hover:text-fg', className)}>
        {icon}
        {now}
        {live}
      </button>
    );
  return (
    <>
      <IconButton label={now} onClick={onClick} className={className} tip={tip} data-state={state}>
        {icon}
      </IconButton>
      {live}
    </>
  );
}
