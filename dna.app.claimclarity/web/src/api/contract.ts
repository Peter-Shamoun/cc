import type {
  AssistantView as LegacyAssistantView, CalloutPart, ChartPart, CodePart, Column, ColumnType, ErrorPart,
  FilePart, ID, ImagePart, ISODate, Part as LegacyPart, ReasoningPart, Sensitivity, StatusPart, TablePart,
  TextPart, ToolCallPart, ArtifactPart, PartBase, StreamEvent as LegacyStreamEvent,
} from '../lib/contract';
import { reduce as legacyReduce } from '../lib/contract';
import type { ErrorCode, PlotHeader, PlotRow, Source } from '../contract/v1.gen';
import { checkPlot, plotToVegaLite, type PlotRule } from '../contract/plot';
import { EVENT_SHAPES } from '../contract/v1.gen';

export type {
  CalloutPart, ChartPart, CodePart, Column, ColumnType, ErrorPart, FilePart, ID, ImagePart, ISODate, ReasoningPart,
  Sensitivity, StatusPart, TablePart, TextPart, ToolCallPart, ArtifactPart, PartBase,
};

export const CONTRACT_VERSION = '1.27.0';

type AbstainCategory = 'out_of_scope' | 'phi_request' | 'data_unavailable' | 'ambiguous' | 'low_confidence' | 'unsupported' | 'policy' | 'query_time_limit';
export interface AbstainPart extends PartBase {
  type: 'abstain';
  category: AbstainCategory;
  reason: string;
  details?: string;
  suggestions: { id: ID; text: string }[];
}

export interface ClarificationPart extends PartBase {
  type: 'clarification';
  clarificationId: ID;
  question: string;
  choices?: { id: ID; label: string; description?: string }[];
  questions?: ClarifyQuestion[];
  allowFreeText: boolean;
  multiSelect?: boolean;
  expiresAt?: ISODate;
  answered?: boolean;
}

export interface ClarifyQuestion {
  id: ID;
  header: string;
  question: string;
  options: { id: ID; label: string; description: string }[];
  multiSelect?: boolean;
}

export interface ClarifyAnswer { questionId: ID; choiceIds?: ID[]; otherText?: string; skipped?: boolean }

export type Part = LegacyPart | AbstainPart | ClarificationPart;


export interface ColumnSummary { name: string; type?: ColumnType }
export interface StepError { code: string; message: string }
export interface ModelRef { model: string; tier?: 'small' | 'medium' | 'large'; provider?: string }

export interface LatencyStages { plan: number; sql: number; repair: number; checks: number; render: number }

export interface Usage {
  queries: number;
  elapsedMs: number;
  tokens?: { input: number; output: number; cacheRead?: number; cacheWrite?: number };
  costUsd?: number;
  costIsEstimate?: boolean;
  latency?: {
    firstEventMs?: number; firstStepMs?: number; firstTokenMs?: number; modelMs?: number; sqlMs?: number; queueMs?: number; totalMs: number;
    stages?: LatencyStages;
  };
  models?: { model: string; role?: string; inputTokens: number; outputTokens: number; costUsd?: number; calls?: number }[];
}

export type RegenerateStyle = 'default' | 'concise' | 'detailed';

export type FinishReason = 'stop' | 'abstain' | 'needs_input' | 'error' | 'aborted';


interface Seq { seq: number }

export interface MessageStartEvent extends Seq {
  type: 'message.start'; messageId: ID; conversationId: ID; contractVersion: string;
  model?: string; parentId?: ID;
  resumeOf?: { clarificationId: ID; messageId: ID };
  regenerateOf?: ID;
  regenerateStyle?: RegenerateStyle;
  editOf?: ID;
}
export interface StatusEvent extends Seq { type: 'status'; label: string | null }

type SqlPurpose = 'explore' | 'answer' | 'candidate' | 'repair' | 'check';
export interface StepSqlRunningEvent extends Seq {
  type: 'step.sql_running'; stepId: ID; sql: string; purpose: SqlPurpose; attempt: number;
  candidateId?: ID; repairOf?: ID; label?: string;
}
export interface StepSqlResultEvent extends Seq {
  type: 'step.sql_result'; stepId: ID; ok: boolean; elapsedMs: number;
  rowCount?: number; columns?: ColumnSummary[]; truncated?: boolean; error?: StepError;
}
export interface StepRepairAttemptEvent extends Seq {
  type: 'step.repair_attempt'; stepId: ID; failedStepId: ID; attempt: number; maxAttempts?: number;
  error: StepError; revisedSql: string; explanation?: string;
}
type CheckVerdict = 'pass' | 'warn' | 'fail';
export interface StepCheckEvent extends Seq {
  type: 'step.check'; stepId: ID; check: string; verdict: CheckVerdict; message: string;
  targetStepId?: ID; action?: 'none' | 'repair' | 'caveat' | 'abstain' | 'escalate' | 'clarify';
}
export interface StepExploreEvent extends Seq {
  type: 'step.explore'; stepId: ID; probe: 'list_views' | 'describe_view' | 'sample_values' | 'lookup_values' | 'lookup_glossary' | 'lookup_dictionary' | 'search_examples' | 'profile' | (string & {});
  target?: string; summary: string; elapsedMs?: number;
}
export interface Candidate { candidateId: ID; label?: string; sql: string; ok: boolean; rowCount?: number; score?: number; agreesWith?: ID[]; stepId?: ID }
export interface StepCandidatesEvent extends Seq {
  type: 'step.candidates'; stepId: ID; candidates: Candidate[]; chosenId: ID | null; method: string; rationale?: string;
}
export interface EscalationEvent extends Seq {
  type: 'escalation'; from: ModelRef; to: ModelRef; reason: string;
  trigger: 'verifier_fail' | 'low_confidence' | 'repair_exhausted' | 'complexity' | 'disagreement' | 'user';
  stepId?: ID;
}
export interface TextStartEvent extends Seq { type: 'text.start'; partId: ID }
export interface TextDeltaEvent extends Seq { type: 'text.delta'; partId: ID; delta: string }
export interface TextEndEvent extends Seq { type: 'text.end'; partId: ID }
export interface ReasoningDeltaEvent extends Seq { type: 'reasoning.delta'; partId: ID; delta: string }
export interface ReasoningEndEvent extends Seq { type: 'reasoning.end'; partId: ID; durationMs: number }
export interface CodeDeltaEvent extends Seq { type: 'code.delta'; partId: ID; delta: string }
export interface TableStartEvent extends Seq {
  type: 'table.start'; partId: ID; columns: Column[]; title?: string; sensitivity?: Sensitivity; stepId?: ID; sqlPartId?: ID;
}
export interface TableRowsEvent extends Seq { type: 'table.rows'; partId: ID; offset: number; rows: unknown[][] }
export interface ChartStartEvent extends Seq {
  type: 'chart.start'; partId: ID; plot: PlotHeader; alt?: string; tablePartId?: ID; sensitivity?: Sensitivity;
}
export interface ChartPointsEvent extends Seq { type: 'chart.points'; partId: ID; offset: number; rows: PlotRow[] }
export interface PartEvent extends Seq { type: 'part'; part: Part }
export interface PartPatchEvent extends Seq { type: 'part.patch'; partId: ID; patch: Record<string, unknown> }
export interface MessageEndEvent extends Seq {
  type: 'message.end'; messageId: ID; finishReason: FinishReason; usage: Usage;
  conversationTitle?: string;
  sources?: Source[];
}
export interface HeartbeatEvent { type: 'heartbeat'; at?: ISODate }

export type StepEvent = StepSqlRunningEvent | StepSqlResultEvent | StepRepairAttemptEvent | StepCheckEvent | StepExploreEvent | StepCandidatesEvent;

export type StreamEvent =
  | MessageStartEvent | StatusEvent | StepEvent | EscalationEvent
  | TextStartEvent | TextDeltaEvent | TextEndEvent | ReasoningDeltaEvent | ReasoningEndEvent | CodeDeltaEvent
  | TableStartEvent | TableRowsEvent | ChartStartEvent | ChartPointsEvent | PartEvent | PartPatchEvent | MessageEndEvent | HeartbeatEvent;

export const EVENT_TYPES = [
  'message.start', 'status', 'step.sql_running', 'step.sql_result', 'step.repair_attempt', 'step.check', 'step.explore',
  'step.candidates', 'escalation', 'text.start', 'text.delta', 'text.end', 'reasoning.delta', 'reasoning.end',
  'code.delta', 'table.start', 'table.rows', 'chart.start', 'chart.points', 'part', 'part.patch', 'message.end', 'heartbeat',
] as const satisfies readonly StreamEvent['type'][];

export const PART_TYPES = [
  'text', 'reasoning', 'status', 'tool_call', 'table', 'file', 'image', 'chart', 'code', 'callout', 'artifact', 'error',
  'abstain', 'clarification',
] as const satisfies readonly Part['type'][];

const STEP_TYPES = new Set<string>(['step.sql_running', 'step.sql_result', 'step.repair_attempt', 'step.check', 'step.explore', 'step.candidates']);
export function isStepEvent(ev: { type: string }): ev is StepEvent {
  return STEP_TYPES.has(ev.type);
}


export type { Capabilities } from '../contract/v1.gen';
export type { PlotSpec, PlotHeader, PlotRow, PlotKind, PlotFormat } from '../contract/v1.gen';
export type { Feedback, FeedbackRating, FeedbackReason, FeedbackRequest } from '../contract/v1.gen';
export type { Source, ConversationExport } from '../contract/v1.gen';


export type DemoScenario =
  'table' | 'chart' | 'repair' | 'abstain' | 'clarify' | 'escalation' | 'candidates' | 'error' | 'slow' | 'report' | 'empty' | 'multi_table' | 'long_sql' | 'many_repairs' | 'clarify_nested' | 'clarify_multi' | 'escalation_abstain' | 'cancel_plan' | 'cancel_sql' | 'cancel_repair' | 'cancel_candidates' | 'cancel_escalation' | 'cancel_render';

export interface ChatRequest {
  conversationId?: ID;
  messages: { id?: ID; role: 'user'; text: string; parentId?: ID; editOf?: ID }[];
  options?: Record<string, unknown>;
  resume?: { clarificationId: ID; choiceIds?: ID[]; text?: string; answers?: ClarifyAnswer[] };
  regenerate?: { messageId: ID; style?: RegenerateStyle };
  scenario?: DemoScenario;
}

export interface HttpError { error: { code: ErrorCode; message: string; legacyCode?: string; maxBytes?: number } }


export interface StepView {
  stepId: ID;
  kind: 'sql' | 'repair' | 'check' | 'explore' | 'candidates' | 'escalation';
  state: 'running' | 'ok' | 'error' | 'warn';
  events: (StepEvent | EscalationEvent)[];
}

export interface AssistantViewV1 extends Omit<LegacyAssistantView, 'finishReason' | 'usage' | 'parts'> {
  parts: Part[];
  steps: StepView[];
  escalations: EscalationEvent[];
  finishReason?: FinishReason;
  usage?: Usage;
  contractVersion?: string;
  lastSeq: number;
  streamingTables?: ID[];
  streamingCharts?: ID[];
  rejectedCharts?: { partId: ID; rules: PlotRule[] }[];
  sources?: Source[];
}

export function newAssistantViewV1(id: ID): AssistantViewV1 {
  return { id, role: 'assistant', parts: [], createdAt: new Date().toISOString(), streaming: true, status: null, openText: [], steps: [], escalations: [], lastSeq: -1 };
}

function stepKind(ev: StepEvent | EscalationEvent): StepView['kind'] {
  switch (ev.type) {
    case 'step.sql_running': case 'step.sql_result': return 'sql';
    case 'step.repair_attempt': return 'repair';
    case 'step.check': return 'check';
    case 'step.explore': return 'explore';
    case 'step.candidates': return 'candidates';
    default: return 'escalation';
  }
}

function stepState(ev: StepEvent | EscalationEvent, prev?: StepView['state']): StepView['state'] {
  switch (ev.type) {
    case 'step.sql_running': return 'running';
    case 'step.sql_result': return ev.ok ? 'ok' : 'error';
    case 'step.check': return ev.verdict === 'pass' ? 'ok' : ev.verdict === 'warn' ? 'warn' : 'error';
    case 'step.candidates': return ev.chosenId ? 'ok' : 'warn';
    default: return prev === 'running' ? 'running' : 'ok';
  }
}

function upsertStep(steps: StepView[], stepId: ID, ev: StepEvent | EscalationEvent): StepView[] {
  const i = steps.findIndex((s) => s.stepId === stepId);
  if (i === -1) return [...steps, { stepId, kind: stepKind(ev), state: stepState(ev), events: [ev] }];
  const cur = steps[i];
  const next = steps.slice();
  next[i] = { ...cur, state: stepState(ev, cur.state), events: [...cur.events, ev] };
  return next;
}

export function reduceV1(m: AssistantViewV1, ev: StreamEvent | { type: string; seq?: number }): AssistantViewV1 {
  if (!wellFormed(ev)) return m;
  try {
    return reduceWellFormed(m, ev);
  } catch {
    return m;
  }
}

const KIND_OK: Record<string, (x: unknown) => boolean> = {
  string: (x) => typeof x === 'string',
  boolean: (x) => typeof x === 'boolean',
  integer: (x) => Number.isInteger(x),
  number: (x) => typeof x === 'number' && Number.isFinite(x),
  object: (x) => x !== null && typeof x === 'object' && !Array.isArray(x),
  array: (x) => Array.isArray(x),
  null: (x) => x === null,
};
const isObj = KIND_OK.object;

export function wellFormed(ev: unknown): boolean {
  if (!isObj(ev) || typeof (ev as { type?: unknown }).type !== 'string') return false;
  const e = ev as Record<string, unknown> & { type: string };
  if (e.seq !== undefined && !(Number.isInteger(e.seq) && (e.seq as number) >= 0)) return false;
  const shape = EVENT_SHAPES[e.type];
  if (!shape) return true;
  for (const [field, kinds] of Object.entries(shape)) {
    const x = e[field];
    if (x === undefined) {
      if (/([iI]d|delta)$/.test(field) || kinds.length === 0 || kinds.includes('object') || kinds.includes('array')) return false;
      continue;
    }
    if (kinds.length && !kinds.some((k) => KIND_OK[k]?.(x) ?? true)) return false;
  }
  if (e.type === 'part' && !(isObj(e.part) && typeof (e.part as Part).id === 'string' && typeof (e.part as Part).type === 'string')) return false;
  if (e.type === 'table.rows' && !((e.rows as unknown[]).every(Array.isArray) && (e.offset as number) >= 0)) return false;
  if (e.type === 'chart.points' && !((e.rows as unknown[]).every(isObj) && (e.offset as number) >= 0)) return false;
  return true;
}

function overlay<T>(rows: readonly T[], offset: number, chunk: readonly T[]): T[] {
  if (!Number.isInteger(offset) || offset < 0 || offset > rows.length) return rows as T[];
  const out = rows.slice();
  chunk.forEach((r, j) => { out[offset + j] = r; });
  return out;
}

function reject(m: AssistantViewV1, partId: ID, rules: PlotRule[]): AssistantViewV1 {
  return {
    ...m,
    parts: m.parts.filter((p) => p.id !== partId),
    streamingCharts: (m.streamingCharts ?? []).filter((id) => id !== partId),
    rejectedCharts: [...(m.rejectedCharts ?? []).filter((r) => r.partId !== partId), { partId, rules }],
  };
}

export const reduceV1Strict = (m: AssistantViewV1, ev: StreamEvent | { type: string; seq?: number }): AssistantViewV1 =>
  reduceWellFormed(m, ev);

function reduceWellFormed(m: AssistantViewV1, ev: StreamEvent | { type: string; seq?: number }): AssistantViewV1 {
  const e = ev as StreamEvent;
  if (e.type === 'heartbeat') return m;
  const seq = (ev as { seq?: number }).seq;
  if (typeof seq === 'number') {
    if (seq <= m.lastSeq) return m;
    m = { ...m, lastSeq: seq };
  }
  if (isStepEvent(e)) return { ...m, status: m.status, steps: upsertStep(m.steps, e.stepId, e) };
  switch (e.type) {
    case 'escalation': {
      const sid = e.stepId ?? `esc-${m.escalations.length}`;
      return { ...m, escalations: [...m.escalations, e], steps: upsertStep(m.steps, sid, e) };
    }
    case 'message.start':
      return { ...m, id: e.messageId, streaming: true, contractVersion: e.contractVersion };
    case 'message.end': {
      const steps = m.steps.map((s) => (s.state === 'running' ? { ...s, state: e.finishReason === 'aborted' ? 'error' as const : 'ok' as const } : s));
      const partial = new Set([...(m.streamingTables ?? []), ...(m.streamingCharts ?? [])]);
      const parts = partial.size ? m.parts.filter((p) => !partial.has(p.id)) : m.parts;
      return { ...m, steps, parts, streamingTables: [], streamingCharts: [], streaming: false, status: null, openText: [], finishReason: e.finishReason, usage: e.usage, sources: e.sources };
    }
    case 'table.start': {
      if (m.parts.some((p) => p.id === e.partId)) return m;
      const table = { type: 'table', id: e.partId, columns: e.columns, rows: [], rowCount: 0, title: e.title, sensitivity: e.sensitivity, stepId: e.stepId, sqlPartId: e.sqlPartId } as unknown as Part;
      return { ...m, parts: [...m.parts, table], streamingTables: [...(m.streamingTables ?? []), e.partId] };
    }
    case 'table.rows': {
      if (!(m.streamingTables ?? []).includes(e.partId)) return m;
      return { ...m, parts: m.parts.map((p) => {
        if (p.id !== e.partId || p.type !== 'table') return p;
        const rows = overlay(p.rows, e.offset, e.rows);
        return rows === p.rows ? p : { ...p, rows, rowCount: Math.max(p.rowCount, rows.length) };
      }) };
    }
    case 'chart.start': {
      if (m.parts.some((p) => p.id === e.partId)) return m;
      const bad = checkPlot(e.plot, { header: true });
      if (bad.length) return reject(m, e.partId, bad);
      const chart = {
        type: 'chart', id: e.partId, library: 'vega-lite', plot: { ...e.plot, data: [] }, spec: plotToVegaLite(e.plot),
        data: { name: 'result', values: [] }, title: e.plot.title, alt: e.alt ?? e.plot.title,
        ...(e.tablePartId ? { tablePartId: e.tablePartId } : {}), ...(e.sensitivity ? { sensitivity: e.sensitivity } : {}),
      } as unknown as Part;
      return { ...m, parts: [...m.parts, chart], streamingCharts: [...(m.streamingCharts ?? []), e.partId] };
    }
    case 'chart.points': {
      if (!(m.streamingCharts ?? []).includes(e.partId)) return m;
      const cur = m.parts.find((p) => p.id === e.partId);
      if (!cur || cur.type !== 'chart' || !cur.plot) return m;
      const data = overlay(cur.plot.data, e.offset, e.rows);
      if (data === cur.plot.data) return m;
      const plot = { ...cur.plot, data };
      const bad = checkPlot(plot);
      if (bad.length) return reject(m, e.partId, bad);
      const next = { ...cur, plot, data: { name: 'result', values: data } } as Part;
      return { ...m, parts: m.parts.map((p) => (p.id === e.partId ? next : p)) };
    }
    case 'part': {
      const chart = e.part.type === 'chart' ? e.part
        : e.part.type === 'artifact' && isObj(e.part.content) && (e.part.content as Part).type === 'chart' ? e.part.content as Part : null;
      if (chart && chart.type === 'chart' && chart.plot !== undefined) {
        const bad = checkPlot(chart.plot);
        if (bad.length) return reject(m, e.part.id, bad);
      }
      const next = { ...m, streamingTables: (m.streamingTables ?? []).filter((id) => id !== e.part.id),
        streamingCharts: (m.streamingCharts ?? []).filter((id) => id !== e.part.id) };
      const legacy = legacyReduce(next as unknown as LegacyAssistantView, e as unknown as LegacyStreamEvent);
      return { ...next, parts: legacy.parts as Part[], status: legacy.status, openText: legacy.openText };
    }
    case 'part.patch': case 'text.start': case 'text.delta': case 'text.end':
    case 'reasoning.delta': case 'reasoning.end': case 'code.delta': case 'status': {
      const legacy = legacyReduce(m as unknown as LegacyAssistantView, e as unknown as LegacyStreamEvent);
      return { ...m, parts: legacy.parts as Part[], status: legacy.status, openText: legacy.openText };
    }
    default:
      return m;
  }
}
