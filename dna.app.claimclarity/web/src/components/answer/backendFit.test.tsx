import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { AssistantTurn } from '../Message';
import { stepsOf, summarize } from './normalize';
import { SourcesChip } from './Sources';
import { AbstainCard } from './States';
import { newAssistantViewV1, reduceV1, type AssistantViewV1, type StreamEvent as V1Event } from '../../api/contract';
import type { Step } from './provisional';

vi.mock('vega-embed', () => ({ default: async () => ({ view: { finalize() {}, toImageURL: async () => '' } }) }));
vi.mock('shiki', () => ({ createHighlighter: async () => ({ codeToHtml: (c: string) => `<pre>${c}</pre>` }) }));
afterEach(cleanup);
const v1 = (evs: V1Event[]) => evs.reduce((m, e) => reduceV1(m, e), newAssistantViewV1('a1') as AssistantViewV1);
const ex = (stepId: string, probe: string, target?: string) => ({ type: 'step.explore', stepId, probe, target, summary: 'synthetic', elapsedMs: 10 }) as V1Event;

describe('BACKEND-FIT: the analyst chooses the data, not the user', () => {
  it('explore steps read "Looked at gold.x"; listing reads as the analyst finding tables', () => {
    const steps = stepsOf(v1([ex('x0', 'list_views'), ex('x1', 'describe_view', 'gold.claim_837'), ex('x2', 'sample_values', 'gold.payers')]));
    expect(steps.map((s) => s.label)).toEqual(['Found the tables it can read', 'Looked at gold.claim_837', 'Looked at gold.payers']);
    expect(stepsOf(v1([ex('x3', 'lookup_values', 'payer_name · "Humana" · 10 matches')]))[0].label).toBe('Looked up exact values · payer_name · "Humana" · 10 matches');
    expect(stepsOf(v1([ex('x4', 'sample_values', 'denied')]))[0].label).toBe('Sampled values · denied');
  });
  it('a model-labelled query and the final re-run read in the past tense once done', () => {
    const run = (stepId: string, label: string) => ({ type: 'step.sql_running', stepId, sql: 'SELECT 1', purpose: 'answer', attempt: 1, label }) as V1Event;
    const done = (stepId: string) => ({ type: 'step.sql_result', stepId, ok: true, elapsedMs: 5, rowCount: 3 }) as V1Event;
    const steps = stepsOf(v1([run('q1', 'Checking which payers exist'), done('q1'), run('q2', 'Confirming the result with the full table'), done('q2'),
      run('q3', 'Running the final query'), done('q3')]));
    expect(steps.map((s) => s.label)).toEqual(['Checked which payers exist', 'Confirmed the result with the full table', 'Ran the final query']);
  });
  it('a data escalation reads as using the full EDI data, with the stated reason', () => {
    const esc = (stepId: string, summary: string) => ({ type: 'step.explore', stepId, probe: 'request_escalation', summary, elapsedMs: 5 }) as V1Event;
    const steps = stepsOf(v1([esc('e0', 'Failed: request_escalation requires a reason'), esc('e1', 'Reason: gold.* has no file parse status')]));
    expect(steps.map((s) => [s.label, s.message])).toEqual([
      ['Asked for the full EDI data', 'Failed: request_escalation requires a reason'],
      ['Used the full EDI data', 'Reason: gold.* has no file parse status'],
    ]);
  });
  it('an exploration-only run summarizes as the relations it read', () => {
    const st = (target?: string): Step => ({ id: target ?? 'n', kind: 'explore', state: 'ok', label: 'x', target });
    expect(summarize([st('gold.claim_837')])).toBe('Looked at gold.claim_837');
    expect(summarize([st('gold.claim_837'), st('gold.payers'), st('gold.claim_837')])).toBe('Looked at gold.claim_837, gold.payers');
    expect(summarize([st('a'), st('b'), st('c'), st('d')])).toBe('Looked at a, b +2 more');
    expect(summarize([st()])).toBe('Looked at the data');
  });
  it('the sources chip says "Looked at <relation>" and the popover credits the analyst', () => {
    render(<SourcesChip sources={[{ id: 's1', kind: 'view', name: 'gold.claim_837', label: 'Claims', role: 'answer' }]} parts={[]} />);
    const chip = screen.getByTestId('sources-chip');
    expect(chip.textContent).toBe('Looked atgold.claim_837');
    fireEvent.click(chip);
    expect(screen.getByTestId('sources-popover')).toHaveTextContent('What the analyst used for this answer');
  });
  it('no answer-surface wording or control implies the user chose, scoped or can change the data', () => {
    const { container } = render(
      <>
        <AssistantTurn msg={v1([ex('x1', 'describe_view', 'gold.claim_837'), { type: 'message.end', messageId: 'a1', finishReason: 'stop' } as V1Event])} isLast onOpen={() => {}} onRegenerate={() => {}} onEdit={() => {}} />
        <AbstainCard part={{ type: 'abstain', id: 'ab', category: 'out_of_scope', reason: 'Synthetic.', suggestions: [] } as never} />
      </>,
    );
    const text = container.textContent ?? '';
    expect(text).not.toMatch(/scoped session|your scope|change scope|choose (a )?(data|database|source)|select (a )?(data|database|source)|data source|from this data\b/i);
    expect(container.querySelector('[data-testid="scope-chip"], [aria-label*="scope" i], [aria-label*="data source" i]')).toBeNull();
  });
});
