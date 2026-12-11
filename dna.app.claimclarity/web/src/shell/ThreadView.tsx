import { memo, useEffect, useRef, type CSSProperties, type MutableRefObject, type RefObject } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { AssistantTurn, UserBubble, messageMarkdown, type Artifact } from '../components/Message';
import type { ViewMessage } from '../lib/useChat';
import type { AnyView } from '../components/answer/normalize';
import type { OnReply } from '../components/answer/States';

import type { RegenerateStyle } from '../api/contract';
export interface ThreadActions {
  editAt: (i: number, text: string) => void;
  switchVersion: (i: number, k: number) => void;
  versionOf: (i: number) => { current: number; total: number; answersOnly?: boolean } | undefined;
  openArtifact: (a: Artifact) => void;
  regenerate: (style?: RegenerateStyle) => void;
  editIntoComposer: (t: string) => void;
  send: (t: string) => void;
  reply?: OnReply;
  branch?: (i: number) => void;
}

const LIVE_TAIL = 6;
const VIRTUAL_AT = 30;
const offscreen: CSSProperties = { contentVisibility: 'auto', containIntrinsicSize: 'auto 320px' } as CSSProperties;

interface RowProps {
  msg: ViewMessage;
  index: number;
  isLast: boolean;
  reserve: boolean;
  lazy: boolean;
  busy: boolean;
  vCur?: number;
  vTotal?: number;
  actions: React.MutableRefObject<ThreadActions>;
  afterAnswer?: boolean;
}

const Row = memo(function Row({ msg, index, isLast, reserve, lazy, busy, vCur, vTotal, actions, afterAnswer }: RowProps) {
  const a = actions.current;
  if (msg.role === 'user') {
    return (
      <div data-message-id={msg.id} className={afterAnswer ? 'pt-4' : undefined} data-after-answer={afterAnswer || undefined} style={lazy ? offscreen : undefined}>
        <UserBubble msg={msg} disabled={busy} onEdit={(t) => actions.current.editAt(index, t)}
          version={vCur !== undefined && vTotal !== undefined ? { current: vCur, total: vTotal } : undefined}
          onVersion={(k) => actions.current.switchVersion(index, k)} />
      </div>
    );
  }
  return (
    <div data-message-id={msg.id} style={reserve ? { minHeight: 'calc(100dvh - 330px)' } : lazy ? offscreen : undefined}>
      <AssistantTurn msg={msg as AnyView} isLast={isLast} onOpen={(x) => actions.current.openArtifact(x)} onRegenerate={() => actions.current.regenerate()}
        onEdit={(t) => actions.current.editIntoComposer(t)} onSend={(t) => actions.current.send(t)}
        onReply={a.reply ? (t, r) => actions.current.reply?.(t, r) : undefined}
        version={vCur !== undefined && vTotal !== undefined ? { current: vCur, total: vTotal } : undefined} versionBusy={busy}
        onVersion={(k) => actions.current.switchVersion(index - 1, k)}
        onRefine={isLast ? (style) => actions.current.regenerate(style) : undefined}
        onBranch={a.branch ? () => actions.current.branch?.(index) : undefined} />
    </div>
  );
});

const plainCache = new WeakMap<object, string>();
export function plainText(m: ViewMessage): string {
  const hit = plainCache.get(m);
  if (hit !== undefined) return hit;
  const raw = m.role === 'user' ? m.text : messageMarkdown(m as AnyView);
  const out = raw
    .replace(/```[^\n]*\n?/g, '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, '')
    .replace(/^\s*\|?\s*:?-{2,}.*$/gm, '')
    .replace(/\|/g, ' ')
    .replace(/[*_`~]+/g, '')
    .replace(/[ \t]+/g, ' ')
    .replace(/^ +| +$/gm, '')
    .trim();
  plainCache.set(m, out);
  return out;
}

const Shadow = memo(function Shadow({ msg, start, size }: { msg: ViewMessage; start: number; size: number }) {
  return (
    <div aria-hidden="true" data-find-shadow={msg.id}
      className={`pointer-events-none absolute left-0 top-0 w-full overflow-hidden whitespace-pre-wrap break-words pb-6 text-[15px] leading-7 text-[var(--fg)] ${msg.role === 'user' ? 'pl-[20%] text-right' : ''}`}
      style={{ transform: `translateY(${start}px)`, height: size, contentVisibility: 'auto', containIntrinsicSize: `auto ${size}px` } as CSSProperties}>
      {plainText(msg)}
    </div>
  );
});

function auditVisit(count: number) {
  if (typeof window === 'undefined' || !new URLSearchParams(window.location.search).has('audit')) return;
  const stats = (window.__claimClarityRenderStats ??= { commits: 0, actual: 0, worst: 0, children: 0 });
  stats.children += count;
}

export function ThreadView({ messages, busy, actions, scrollRef, scrollToIndexRef, renderAll }: {
  messages: ViewMessage[];
  busy: boolean;
  actions: ThreadActions;
  scrollRef?: RefObject<HTMLDivElement | null>;
  scrollToIndexRef?: MutableRefObject<((index: number) => void) | null>;
  renderAll?: boolean;
}) {
  const ref = useRef(actions);
  ref.current = actions;
  const n = messages.length;
  const virtual = n > VIRTUAL_AT && !!scrollRef && !renderAll;
  const virtualizer = useVirtualizer({
    count: virtual ? n : 0,
    getScrollElement: () => scrollRef?.current ?? null,
    estimateSize: () => 160,
    overscan: 6,
    getItemKey: (index) => messages[index]?.id ?? index,
    initialRect: { width: 720, height: 800 },
  });
  useEffect(() => () => { if (scrollToIndexRef) scrollToIndexRef.current = null; }, [scrollToIndexRef]);
  if (scrollToIndexRef) {
    scrollToIndexRef.current = virtual
      ? (index) => { virtualizer.scrollToIndex(index, { align: 'start', behavior: 'auto' }); }
      : null;
  }
  const items = virtual ? virtualizer.getVirtualItems() : [];
  auditVisit(virtual ? items.length : n);

  const row = (m: ViewMessage, i: number) => {
    const q = m.role === 'user' ? actions.versionOf(i) : messages[i - 1]?.role === 'user' ? actions.versionOf(i - 1) : undefined;
    const v = q && (m.role === 'user' ? !q.answersOnly : q.answersOnly) ? q : undefined;
    const isLast = i === n - 1;
    return (
      <Row key={('uiKey' in m && m.uiKey) || m.id} msg={m} index={i} isLast={isLast} reserve={isLast && m.role === 'assistant'} lazy={!virtual && i < n - LIVE_TAIL}
        busy={m.role === 'user' || v ? busy : false} vCur={v?.current} vTotal={v?.total} actions={ref}
        afterAnswer={m.role === 'user' && messages[i - 1]?.role === 'assistant'} />
    );
  };

  if (!virtual) {
    return (
      <>
        {messages.map((m, i) => row(m, i))}
      </>
    );
  }

  const shown = new Set(items.map((it) => it.index));
  const all = virtualizer.measurementsCache;
  return (
    <div className="relative w-full" style={{ height: virtualizer.getTotalSize() }}>
      {all.map((it) => {
        const m = messages[it.index];
        return m && !shown.has(it.index) ? <Shadow key={`s-${String(it.key)}`} msg={m} start={it.start} size={it.size} /> : null;
      })}
      {items.map((item) => {
        const m = messages[item.index];
        if (!m) return null;
        return (
          <div key={String(item.key)} data-index={item.index} ref={virtualizer.measureElement}
            className="absolute left-0 top-0 w-full pb-6" style={{ transform: `translateY(${item.start}px)` }}>
            {row(m, item.index)}
          </div>
        );
      })}
    </div>
  );
}
