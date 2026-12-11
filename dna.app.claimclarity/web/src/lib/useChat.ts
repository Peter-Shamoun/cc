import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { AssistantMessage, ID, TablePart, UserMessage } from './contract';
import { newAssistantViewV1, reduceV1, type AssistantViewV1, type ChatRequest, type RegenerateStyle, type Usage } from '../api/contract';
import type { AnalystAdapter, ConnectionInfo, ConnectionState, ThreadSummary, TranscriptStore } from '../adapters/types';

const CONNECTION_LABEL = { offline: 'Offline, waiting for the network…', reconnecting: 'Reconnecting…' } as const;
export const RECONNECT_QUIET_MS = 1000;
const RATE_LIMIT_PREFIX = 'Busy right now';
export function isTransportStatus(s: string | null | undefined): boolean {
  return !!s && (s === CONNECTION_LABEL.offline || s === CONNECTION_LABEL.reconnecting || s.startsWith(RATE_LIMIT_PREFIX));
}
export function transportAnnouncement(status: string | null | undefined, prev: string | null | undefined): string | null {
  if (!status || status === prev) return null;
  if (!status.startsWith(RATE_LIMIT_PREFIX)) return isTransportStatus(status) ? status.replace(/…$/, '') : null;
  const m = /retrying in (\d+)s/.exec(status);
  const wasCounting = !!prev && prev.startsWith(RATE_LIMIT_PREFIX) && /retrying in \d+s/.test(prev);
  if (!m) return wasCounting || !prev?.startsWith(RATE_LIMIT_PREFIX) ? 'Retrying now' : null;
  const n = Number(m[1]);
  const secs = `${n} second${n === 1 ? '' : 's'}`;
  if (!wasCounting) return prev?.startsWith(RATE_LIMIT_PREFIX) ? `Still busy. Retrying in ${secs}.` : `Busy right now. Retrying automatically in ${secs}.`;
  if (n > Number(/retrying in (\d+)s/.exec(prev!)![1])) return `Still busy. Retrying in ${secs}.`;
  return n % 5 === 0 ? `Retrying in ${secs}.` : null;
}
export function rateLimitLabel(msLeft: number): string {
  const s = Math.ceil(msLeft / 1000);
  return s >= 1 ? `${RATE_LIMIT_PREFIX}, retrying in ${s}s…` : `${RATE_LIMIT_PREFIX}, retrying…`;
}
import { shortTitle } from '../shell/title';
import { frameBatch } from './frameBatch';
import { createTableReveal, prefersReducedMotion } from './tableReveal';
import { foldThread } from './threadTree';

const uid = (p: string) => `${p}_${Math.random().toString(36).slice(2, 10)}`;
export type ViewMessage = UserMessage | (AssistantViewV1 & { uiKey?: string; regenerateStyle?: RegenerateStyle; interrupted?: boolean });

function toView(m: UserMessage | AssistantMessage): ViewMessage {
  if (m.role === 'user') return m;
  const v = m as AssistantMessage & Partial<AssistantViewV1>;
  return { ...v, parts: v.parts as AssistantViewV1['parts'], streaming: false, status: null, openText: [], steps: v.steps ?? [], escalations: v.escalations ?? [], lastSeq: -1 };
}

export function withInterrupted(msgs: ViewMessage[]): ViewMessage[] {
  const last = msgs[msgs.length - 1];
  if (!last || last.role !== 'user') return msgs;
  const id = uid('a');
  let v = newAssistantViewV1(id) as AssistantViewV1;
  v = reduceV1(v, { type: 'part', part: { type: 'error', id: uid('err'), code: 'internal', title: 'Response interrupted', message: 'This answer stopped before it finished. Retry to ask again.', retryable: true } } as never);
  v = reduceV1(v, { type: 'message.end', messageId: id, finishReason: 'error', usage: { queries: 0, elapsedMs: 0 } } as never);
  return [...msgs, { ...v, streaming: false, status: null, openText: [], uiKey: id, interrupted: true }];
}

export function markAnswered(msgs: ViewMessage[]): ViewMessage[] {
  return msgs.map((m, i) => {
    if (m.role !== 'assistant' || i === msgs.length - 1) return m;
    if (!m.parts.some((p) => p.type === 'clarification' && !p.answered)) return m;
    return { ...m, parts: m.parts.map((p) => (p.type === 'clarification' && !p.answered ? { ...p, answered: true } : p)) };
  });
}

function partialUsage(view: AssistantViewV1, startedAt: number): Usage {
  if (view.usage) return view.usage;
  const queries = view.steps.filter((s) => s.kind === 'sql' && s.events.some((e) => e.type === 'step.sql_result')).length;
  return { queries, elapsedMs: Math.max(0, Date.now() - startedAt) };
}

const draftTitle = (text: string) => shortTitle(text);

export function useChat(adapter: AnalystAdapter, store: TranscriptStore) {
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [convId, setConvId] = useState<ID | null>(null);
  const [messages, setMessages] = useState<ViewMessage[]>([]);
  const [busy, setBusy] = useState(false);
  const [branches, setBranches] = useState<Record<number, { versions: ViewMessage[][]; idx: number }>>({});
  const persist = (m: ViewMessage): UserMessage | AssistantMessage => {
    if (m.role === 'user') return m;
    const { streaming: _s, status: _st, openText: _o, lastSeq: _l, ...rest } = m;
    void _s; void _st; void _o; void _l;
    return rest as unknown as AssistantMessage;
  };
  const abortRef = useRef<AbortController | null>(null);
  const runRef = useRef(0);
  const runTokenSeq = useRef(0);
  const liveRunsRef = useRef(new Map<ID, { ctrl: AbortController; token: number; snapshot: () => ViewMessage[]; streaming: () => boolean; discarded: boolean }>());
  const detach = () => {
    runRef.current = 0;
    abortRef.current = null;
  };
  const messagesRef = useRef(messages);
  useLayoutEffect(() => { messagesRef.current = messages; }, [messages]);

  const refresh = useCallback(async () => setThreads((await store.listConversations()).items), [store]);
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- loads the external transcript store; setState runs after the await
    refresh();
  }, [refresh]);

  const open = useCallback(async (id: ID) => {
    detach();
    const live = liveRunsRef.current.get(id);
    if (live) {
      runRef.current = live.token;
      abortRef.current = live.ctrl;
      setConvId(id);
      setBranches({});
      setMessages(live.snapshot());
      setBusy(live.streaming());
      return;
    }
    setBusy(false);
    const c = await store.getConversation(id);
    setConvId(c ? id : null);
    const { visible, branches: b } = foldThread(c ? c.messages.map(toView) : []);
    setBranches(b);
    setMessages(withInterrupted(markAnswered(visible)));
  }, [store]);

  const newChat = useCallback(() => {
    detach();
    setBusy(false);
    setConvId(null);
    setBranches({});
    setMessages([]);
  }, []);

  const run = useCallback(async (cid: ID, history: ViewMessage[], opts: { resume?: ChatRequest['resume']; regenerate?: ChatRequest['regenerate'] } = {}) => {
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const placeholder = uid('a');
    let view: AssistantViewV1 & { uiKey?: string; regenerateStyle?: RegenerateStyle } = { ...newAssistantViewV1(placeholder), uiKey: placeholder };
    const startedAt = Date.now();
    history = markAnswered(history);
    const token = ++runTokenSeq.current;
    runRef.current = token;
    const current = () => runRef.current === token;
    const reveal = createTableReveal();
    const shown = () => (reveal.active ? { ...view, streaming: true, parts: reveal.apply(view.parts) } : view);
    const batch = frameBatch(() => { if (current()) setMessages([...history, shown()]); });
    const set = batch.now;
    const schedule = batch.schedule;
    let drained: (() => void) | null = null;
    const revealLoop = frameBatch(() => {
      if (!current() || ctrl.signal.aborted) { reveal.finish(); drained?.(); return; }
      if (reveal.step()) revealLoop.schedule();
      else drained?.();
      batch.now();
    });
    const live = { ctrl, token, snapshot: () => [...history, shown()], streaming: () => view.streaming, discarded: false };
    liveRunsRef.current.set(cid, live);
    set();
    setBusy(true);
    const wire = history.map((m) => ({ id: m.id, role: m.role, text: m.role === 'user' ? m.text : m.parts.map((p) => (p.type === 'text' ? p.text : '')).join('\n'), ...(m.role === 'user' && m.parentId ? { parentId: m.parentId } : {}), ...(m.role === 'user' && m.editOf ? { editOf: m.editOf } : {}) }));
    let serverStatus: string | null = null;
    let countdown: ReturnType<typeof setInterval> | undefined;
    let quiet: ReturnType<typeof setTimeout> | undefined;
    const stopCountdown = () => {
      if (countdown !== undefined) { clearInterval(countdown); countdown = undefined; }
      if (quiet !== undefined) { clearTimeout(quiet); quiet = undefined; }
    };
    const isTransport = isTransportStatus;
    const onConnection = (state: ConnectionState, info?: ConnectionInfo) => {
      stopCountdown();
      if (!view.streaming || !current()) return;
      if (state === 'live') { if (isTransport(view.status)) { view = { ...view, status: serverStatus }; set(); } return; }
      if (!isTransport(view.status)) serverStatus = view.status ?? null;
      if (state === 'reconnecting' && !isTransport(view.status)) {
        quiet = setTimeout(() => {
          quiet = undefined;
          if (!view.streaming || !current()) return;
          view = { ...view, status: CONNECTION_LABEL.reconnecting };
          set();
        }, RECONNECT_QUIET_MS);
        return;
      }
      if (state === 'rate_limited') {
        const until = Date.now() + (info?.retryInMs ?? 0);
        const tick = () => {
          if (!view.streaming || !current()) return stopCountdown();
          view = { ...view, status: rateLimitLabel(until - Date.now()) };
          set();
        };
        tick();
        countdown = setInterval(tick, 1000);
        return;
      }
      view = { ...view, status: CONNECTION_LABEL[state] };
      set();
    };
    let reloaded = false;
    try {
      for await (const ev of adapter.streamTurn({ conversationId: cid, messages: wire, signal: ctrl.signal, ...(opts.resume ? { resume: opts.resume } : {}), ...(opts.regenerate ? { regenerate: opts.regenerate } : {}), onConnection })) {
        view = reduceV1(view, ev);
        if (ev.type === 'message.start') {
          const rs = (ev as { regenerateStyle?: RegenerateStyle }).regenerateStyle;
          if (rs && rs !== 'default') view = { ...view, regenerateStyle: rs };
        }
        if (ev.type === 'part' && ev.part.type === 'table' && !prefersReducedMotion() && reveal.note(view.parts) && !revealLoop.pending) revealLoop.schedule();
        if (ev.type === 'text.delta' || ev.type === 'reasoning.delta') schedule();
        else set();
        if (ev.type === 'message.end') break;
      }
    } catch (e) {
      if ((e as Error).name === 'StreamGoneError' && !ctrl.signal.aborted) {
        const saved = await store.getConversation(cid).catch(() => undefined);
        const done = saved?.messages.find((m) => m.role === 'assistant' && m.id === view.id);
        if (done) { view = toView(done) as typeof view; reloaded = true; }
      }
      if ((e as Error).name !== 'AbortError' && !ctrl.signal.aborted && !reloaded) {
        view = reduceV1(view, { type: 'part', part: { type: 'error', id: uid('err'), code: 'internal', title: 'Connection lost', message: 'Response interrupted.', retryable: true } });
        if (view.streaming) view = reduceV1(view, { type: 'message.end', messageId: view.id, finishReason: 'error', usage: partialUsage(view, startedAt) } as never);
      }
    }
    stopCountdown();
    if (reveal.active && current() && !ctrl.signal.aborted) {
      await new Promise<void>((resolve) => { drained = resolve; if (!revealLoop.pending) revealLoop.schedule(); setTimeout(resolve, 1000); });
    }
    reveal.finish();
    if (ctrl.signal.aborted && view.streaming) view = reduceV1(view, { type: 'message.end', messageId: view.id, finishReason: 'aborted', usage: partialUsage(view, startedAt) } as never);
    view = { ...view, streaming: false, status: null, openText: [] };
    set();
    if (current()) setBusy(false);
    if (!live.discarded) await store.appendMessage(cid, persist(view));
    if (liveRunsRef.current.get(cid) === live) liveRunsRef.current.delete(cid);
    refresh();
  }, [adapter, refresh, store]);

  const startingRef = useRef(false);
  const claim = async (work: () => Promise<void>) => {
    if (startingRef.current) return;
    startingRef.current = true;
    try { await work(); } finally { startingRef.current = false; }
  };

  const send = useCallback(async (text: string, opts?: { resume?: ChatRequest['resume'] }) => {
    const t = text.trim();
    if (!t || busy || startingRef.current) return;
    await claim(async () => {
      const cid = convId ?? uid('c');
      if (!convId) setConvId(cid);
      const user: UserMessage = { id: uid('u'), role: 'user', text: t, createdAt: new Date().toISOString() };
      await store.appendMessage(cid, user, draftTitle(t));
      refresh();
      await run(cid, [...messages, user], { resume: opts?.resume });
    });
  }, [busy, convId, messages, refresh, run, store]);

  const stop = useCallback(() => abortRef.current?.abort(), []);

  const regenerate = useCallback((style: RegenerateStyle = 'default') => claim(async () => {
    if (!convId || busy) return;
    const lastUserIdx = messages.map((m) => m.role).lastIndexOf('user');
    if (lastUserIdx < 0) return;
    const prev = messages.slice(lastUserIdx + 1).find((m) => m.role === 'assistant');
    const regen = prev && !prev.id.startsWith('a_') ? (style === 'default' ? { messageId: prev.id } : { messageId: prev.id, style }) : undefined;
    if (prev && !('interrupted' in prev && prev.interrupted)) {
      const tail = messages.slice(lastUserIdx);
      const b = branches[lastUserIdx] ?? { versions: [tail], idx: 0 };
      const versions = [...b.versions];
      versions[b.idx] = tail;
      versions.push([messages[lastUserIdx]]);
      setBranches((all) => ({ ...Object.fromEntries(Object.entries(all).filter(([k]) => Number(k) < lastUserIdx)), [lastUserIdx]: { versions, idx: versions.length - 1 } }));
    }
    await store.truncateAfter(convId, messages[lastUserIdx].id);
    await run(convId, messages.slice(0, lastUserIdx + 1), { regenerate: regen });
  }), [branches, busy, convId, messages, run, store]);

  const remove = useCallback(async (id: ID) => {
    const live = liveRunsRef.current.get(id);
    if (live) { live.discarded = true; live.ctrl.abort(); liveRunsRef.current.delete(id); }
    await store.deleteConversation(id);
    if (convId === id) newChat();
    refresh();
  }, [convId, newChat, refresh, store]);

  const editAt = useCallback((i: number, text: string) => claim(async () => {
    const t = text.trim();
    const old = messages[i];
    if (!convId || busy || !t || old?.role !== 'user' || t === old.text) return;
    const tail = messages.slice(i);
    const b = branches[i] ?? { versions: [tail], idx: 0 };
    const versions = [...b.versions];
    versions[b.idx] = tail;
    const user: UserMessage = { id: uid('u'), role: 'user', text: t, createdAt: new Date().toISOString(), editOf: old.id, ...(i > 0 ? { parentId: messages[i - 1].id } : {}) };
    versions.push([user]);
    setBranches((all) => ({ ...Object.fromEntries(Object.entries(all).filter(([k]) => Number(k) < i)), [i]: { versions, idx: versions.length - 1 } }));
    const prefix = messages.slice(0, i);
    await store.replaceMessages(convId, [...prefix, user].map(persist));
    await run(convId, [...prefix, user]);
  }), [branches, busy, convId, messages, run, store]);

  const switchVersion = useCallback(async (i: number, k: number) => {
    const b = branches[i];
    if (!convId || busy || !b || k < 0 || k >= b.versions.length || k === b.idx) return;
    const versions = [...b.versions];
    versions[b.idx] = messages.slice(i);
    const next = [...messages.slice(0, i), ...versions[k]];
    setBranches((all) => ({ ...Object.fromEntries(Object.entries(all).filter(([key]) => Number(key) < i)), [i]: { versions, idx: k } }));
    setMessages(next);
    await store.replaceMessages(convId, next.map(persist));
  }, [branches, busy, convId, messages, store]);

  const branchAt = useCallback(async (index: number): Promise<ID | null> => {
    const target = messages[index];
    if (busy || !convId || !target || target.role !== 'assistant' || target.streaming) return null;
    const path = messages.slice(0, index + 1).filter((m) => !('interrupted' in m && m.interrupted));
    const cid = uid('c');
    const source = threads.find((t) => t.id === convId)?.title ?? 'Chat';
    const title = `Branch · ${source}`.slice(0, 120);
    for (const m of path) await store.appendMessage(cid, persist(m), title);
    await open(cid);
    await refresh();
    return cid;
  }, [busy, convId, messages, open, refresh, store, threads]); // eslint-disable-line react-hooks/exhaustive-deps

  const rename = useCallback(async (id: ID, title: string) => {
    await store.renameConversation(id, title);
    refresh();
  }, [refresh, store]);

  const setFlag = useCallback(async (id: ID, patch: { pinned?: boolean; archived?: boolean }, call: () => Promise<void> | undefined) => {
    let before: ThreadSummary | undefined;
    const apply = (t: ThreadSummary): ThreadSummary => ({ ...t, ...patch, ...(patch.archived ? { pinned: false } : {}), ...(patch.pinned ? { archived: false } : {}) });
    setThreads((all) => all.map((t) => (t.id === id ? ((before = t), apply(t)) : t)));
    try {
      await call();
    } catch (e) {
      if (before) { const prev = before; setThreads((all) => all.map((t) => (t.id === id ? prev : t))); }
      throw e;
    } finally {
      refresh();
    }
  }, [refresh]);

  const pin = useCallback((id: ID, pinned: boolean) => setFlag(id, { pinned }, () => store.setPinned?.(id, pinned)), [setFlag, store]);
  const archive = useCallback((id: ID, archived: boolean) => setFlag(id, { archived }, () => store.setArchived?.(id, archived)), [setFlag, store]);

  const versionOf = (i: number) => {
    const b = branches[i];
    return b ? { current: b.idx + 1, total: b.versions.length, answersOnly: b.versions.every((v) => v[0]?.id === b.versions[0][0]?.id) } : undefined;
  };

  useEffect(() => {
    if (typeof window === 'undefined' || !new URLSearchParams(window.location.search).has('audit')) return;
    const paragraph = (i: number) =>
      `Denial rate for group ${i} is ${((i * 3) % 19) + 4}%. **Net** of reversals, the month moved about ${(i % 5) + 1} points.\n\n- Check the payer mix\n- September is still open`;
    const assistant = (id: string, parts: AssistantViewV1['parts']): ViewMessage => ({
      id, role: 'assistant', createdAt: '2026-10-01T00:00:00Z', streaming: false, status: null, openText: [], parts, steps: [], escalations: [], lastSeq: -1,
    });
    window.__claimClarityAudit = {
      seedMessages(count: number) {
        const msgs: ViewMessage[] = [];
        for (let i = 0; i < count; i++) {
          if (i % 2 === 0) msgs.push({ id: `u${i}`, role: 'user', text: `What changed in denial rate for payer group ${i}?`, createdAt: '2026-10-01T00:00:00Z' });
          else msgs.push(assistant(`a${i}`, [{ type: 'text', id: `t${i}`, text: paragraph(i) }]));
        }
        setConvId('audit');
        setBranches({});
        setBusy(false);
        setMessages(msgs);
      },
      seedTable(rowCount: number) {
        const columns: TablePart['columns'] = [
          { key: 'payer', label: 'Payer', type: 'string' },
          { key: 'claims', label: 'Claims', type: 'integer' },
          { key: 'rate', label: 'Denial rate', type: 'percent' },
          { key: 'amt', label: 'Denied $', type: 'currency' },
        ];
        const rows = Array.from({ length: rowCount }, (_, i) => [`Payer ${i % 80}`, 1000 + i, (i % 50) / 100, Math.round(i * 12.4)]);
        const part: TablePart = { type: 'table', id: 'audit-table', title: 'Preview', columns, rows, rowCount, source: { views: ['gold.claim_837'], elapsedMs: 40 } };
        setConvId('audit');
        setBranches({});
        setBusy(false);
        setMessages([
          { id: 'u-table', role: 'user', text: 'Show the full preview.', createdAt: '2026-10-01T00:00:00Z' },
          assistant('a-table', [part]),
        ]);
      },
      async burst(tokens: number, gapMs = 8) {
        const existing = messagesRef.current;
        const history: ViewMessage[] = existing.length
          ? [...existing, { id: 'u-burst', role: 'user', text: 'Explain the denial trend in detail.', createdAt: '2026-10-01T00:00:00Z' }]
          : [{ id: 'u-burst', role: 'user', text: 'Explain the denial trend in detail.', createdAt: '2026-10-01T00:00:00Z' }];
        let view = newAssistantViewV1('a-burst');
        let seq = 0;
        view = reduceV1(view, { type: 'message.start', seq: seq++, messageId: 'a-burst', conversationId: 'audit', contractVersion: 'v1' });
        view = reduceV1(view, { type: 'text.start', seq: seq++, partId: 'p-burst' });
        setConvId('audit');
        setBusy(true);
        const bits = ['Denial ', 'rates ', 'rose ', 'through ', 'Q3 ', 'for ', 'the ', 'largest ', 'payers. '];
        const batch = frameBatch(() => setMessages([...history, view]));
        batch.now();
        for (let i = 0; i < tokens; i++) {
          view = reduceV1(view, { type: 'text.delta', seq: seq++, partId: 'p-burst', delta: bits[i % bits.length] });
          batch.schedule();
          if (gapMs > 0) await new Promise((resolve) => setTimeout(resolve, gapMs));
        }
        view = reduceV1(view, { type: 'text.end', seq: seq++, partId: 'p-burst' });
        view = { ...view, streaming: false, status: null, openText: [] };
        batch.now();
        setBusy(false);
      },
    };
    return () => { delete window.__claimClarityAudit; };
  }, []);

  return { threads, convId, messages, busy, send, stop, open, newChat, regenerate, remove, editAt, switchVersion, versionOf, rename, pin, canPin: !!store.setPinned, archive, canArchive: !!store.setArchived, refresh, branchAt, canBranch: store.mode === 'ephemeral' };
}
