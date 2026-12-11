import type { ID } from '../../lib/contract';
export type { AbstainPart, ClarificationPart, EscalationEvent, Usage } from '../../api/contract';

export type StepKind = 'sql' | 'repair' | 'check' | 'explore' | 'candidates' | 'escalation' | 'chart' | 'schema' | 'search' | 'other';

type Verdict = 'pass' | 'warn' | 'fail';
export interface CheckResult { name: string; passed: boolean; verdict?: Verdict; detail?: string }
export interface Candidate { id: ID; label: string; sql?: string; maskedLiterals?: number; rowCount?: number; score?: number; note?: string; chosen?: boolean; ok?: boolean }

export interface Step {
  id: ID;
  kind: StepKind;
  label: string;
  target?: string;
  state: 'running' | 'ok' | 'error' | 'warn' | 'cancelled';
  sql?: string;
  maskedLiterals?: number;
  rowCount?: number;
  truncated?: boolean;
  columns?: string[];
  durationMs?: number;
  message?: string;
  error?: string;
  previousSql?: string;
  attempt?: number;
  maxAttempts?: number;
  checks?: CheckResult[];
  candidates?: Candidate[];
  agent?: string;
  resultId?: ID;
}

export interface UsageView {
  queries: number;
  elapsedMs: number;
  inputTokens?: number;
  outputTokens?: number;
  cacheRead?: number;
  costUsd?: number;
  costIsEstimate?: boolean;
  firstTokenMs?: number;
  timing?: { label: string; ms: number }[];
}
