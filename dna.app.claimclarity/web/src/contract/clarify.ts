import type { ClarifyAnswer, ClarifyQuestion, ID } from '../api/contract';

const CLARIFY_LIMITS = { questions: 4, minOptions: 2, maxOptions: 4, header: 12, other: 500 } as const;
const CLARIFY_SKIPPED = 'no preference';

function clean(value: unknown, limit: number): string {
  const one = String(value ?? '').replace(/\s+/g, ' ').trim();
  return Array.from(one).slice(0, limit).join('').trimEnd();
}

export function validateClarifyAnswers(questions: readonly ClarifyQuestion[], answers: readonly ClarifyAnswer[]): string | null {
  if (answers.length > CLARIFY_LIMITS.questions) return 'Too many answers.';
  const byId = new Map(questions.map((q) => [q.id, q]));
  const seen = new Set<ID>();
  for (const a of answers) {
    const q = byId.get(a.questionId);
    if (!q) return "An answer refers to a question that wasn't asked.";
    if (seen.has(q.id)) return 'A question was answered twice.';
    seen.add(q.id);
    const choices = a.choiceIds ?? [];
    const other = clean(a.otherText, CLARIFY_LIMITS.other);
    if (a.skipped) {
      if (choices.length || other) return "A skipped question can't also have an answer.";
      continue;
    }
    if (!choices.length && !other) return 'Pick an option, type an answer, or skip the question.';
    const valid = new Set(q.options.map((o) => o.id));
    if (new Set(choices).size !== choices.length || !choices.every((c) => valid.has(c))) {
      return "An answer picks an option that wasn't offered.";
    }
    if (!q.multiSelect && choices.length + (other ? 1 : 0) > 1) return 'That question takes one answer.';
  }
  return null;
}

export function clarifySummary(questions: readonly ClarifyQuestion[], answers: readonly ClarifyAnswer[]): string {
  const byQ = new Map(answers.map((a) => [a.questionId, a]));
  return questions.map((q) => {
    const a = byQ.get(q.id) ?? { questionId: q.id, skipped: true };
    const picked = new Set(a.choiceIds ?? []);
    const values = q.options.filter((o) => picked.has(o.id)).map((o) => o.label);
    const other = clean(a.otherText, CLARIFY_LIMITS.other);
    if (other) values.push(other);
    return `${q.header}: ${values.length && !a.skipped ? values.join(', ') : CLARIFY_SKIPPED}`;
  }).join('; ');
}

export function clarifyRequest(clarificationId: ID, answers: readonly ClarifyAnswer[]): { clarificationId: ID; answers: ClarifyAnswer[] } {
  return { clarificationId, answers: answers.map((a) => ({ ...a })) };
}
