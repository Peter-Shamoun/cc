import { useEffect, useRef, useState } from 'react';
import { FileText, ListChecks, Loader2, Star } from 'lucide-react';
import { EXAMPLE_CLAIM, asMoney, namesExampleClaim } from './nextBestActionExample';

const NEXT_BEST_ACTION_LOADING_MILLISECONDS = 5000;

export function NextBestActionPage() {
  const [typedClaim, setTypedClaim] = useState('');
  const [result, setResult] = useState<'none' | 'loading' | 'example' | 'not-found'>('none');
  const loadingTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(loadingTimer.current), []);

  const lookUp = () => {
    if (!typedClaim.trim() || result === 'loading') return;
    const found = namesExampleClaim(typedClaim) ? 'example' : 'not-found';
    setResult('loading');
    clearTimeout(loadingTimer.current);
    loadingTimer.current = setTimeout(() => setResult(found), NEXT_BEST_ACTION_LOADING_MILLISECONDS);
  };

  return (
    <div className="flex-1 overflow-y-auto bg-[var(--xifin-soft)] text-[var(--xifin-text)]" style={{ fontFamily: "'Montserrat', var(--font-sans)" }} data-testid="next-best-action-page">
      <div className="mx-auto flex max-w-[1200px] flex-col gap-4 px-6 py-5">
        <header>
          <h1 className="text-[22px] font-extrabold"><span className="mr-2 text-[var(--xifin-blue)]">✦</span>Next Best Action</h1>
          <p className="mt-1 text-sm text-[var(--xifin-muted)]">Rule-based recommendations for a claim: the action for each line, why, and the work queue it routes to.</p>
        </header>

        <form className="flex items-center gap-3 rounded-2xl border border-[var(--xifin-border)] bg-white p-3 shadow-[0_8px_24px_rgba(20,51,96,.045)]"
          onSubmit={(e) => { e.preventDefault(); lookUp(); }}>
          <input value={typedClaim} onChange={(e) => setTypedClaim(e.target.value)} aria-label="Claim number" autoComplete="off"
            placeholder="Enter a claim number, e.g. Claim 000000"
            className="h-10 flex-1 bg-transparent px-1 text-sm outline-none placeholder:text-[var(--xifin-muted)]" />
          <button type="submit" disabled={result === 'loading'} className="disabled:opacity-60 inline-flex items-center gap-2 rounded-[10px] bg-[var(--xifin-blue)] px-4 py-2.5 text-sm font-bold text-white hover:bg-[var(--xifin-blue-hover)]">
            <span aria-hidden>✦</span> Get next best action
          </button>
        </form>
        {result === 'not-found' && <p className="text-sm text-[#b06a00]" role="status">No recommendation is loaded for that claim in this demo.</p>}

        <section className="grid gap-4 lg:grid-cols-[1.1fr_1fr]">
          <Card icon={<FileText size={18} />} title="Claim / Accession Summary">
            {result === 'loading' ? <Loading text="Loading the claim…" /> : result === 'example' ? <ClaimSummary /> : <Placeholder text="No claim loaded yet." />}
          </Card>
          <Card icon={<Star size={18} />} title="Recommended Next Best Action">
            {result === 'loading' ? <Loading text="Working out the next best action…" /> : result === 'example' ? <Recommendation /> : <Placeholder text="Enter a claim number above, then press Get next best action." />}
          </Card>
        </section>
      </div>
    </div>
  );
}

function Card({ icon, title, children }: { icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-[var(--xifin-border)] bg-white p-5 shadow-[0_8px_24px_rgba(20,51,96,.045)]">
      <h2 className="mb-4 flex items-center gap-2 text-[15px] font-bold"><span className="text-[var(--xifin-blue)]">{icon}</span>{title}</h2>
      {children}
    </div>
  );
}

function Loading({ text }: { text: string }) {
  return (
    <p className="flex items-center gap-2 py-6 text-sm text-[var(--xifin-muted)]" role="status">
      <Loader2 size={18} className="animate-spin text-[var(--xifin-blue)]" aria-hidden />{text}
    </p>
  );
}

function Placeholder({ text }: { text: string }) {
  return <div className="flex flex-col items-center gap-3 py-10 text-center text-sm text-[var(--xifin-muted)]"><span aria-hidden className="text-[34px] leading-none">✦</span><p>{text}</p></div>;
}

function ClaimSummary() {
  return (
    <div className="flex flex-col gap-5">
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3">
        {EXAMPLE_CLAIM.summary.map((field) => (
          <div key={field.label}>
            <dt className="text-[11px] font-semibold uppercase tracking-[.03em] text-[var(--xifin-muted)]">{field.label}</dt>
            <dd className="mt-0.5 text-sm font-semibold">{field.value}</dd>
          </div>
        ))}
      </dl>
      <div>
        <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-[.03em] text-[var(--xifin-muted)]">Line-level next best actions</h3>
        <table className="w-full border-collapse text-[13px]">
          <thead>
            <tr className="border-b border-[var(--xifin-border)] text-left text-[11px] uppercase text-[var(--xifin-muted)]">
              <th className="py-1.5 pr-2">CPT</th><th className="py-1.5 pr-2 text-right">Billed</th><th className="py-1.5 pr-2 text-right">Allowed</th>
              <th className="py-1.5 pr-2 text-right">Paid</th><th className="py-1.5 pr-2">Codes</th><th className="py-1.5">Action</th>
            </tr>
          </thead>
          <tbody>
            {EXAMPLE_CLAIM.lines.map((line) => (
              <tr key={line.cpt} className="border-b border-[var(--xifin-border)] align-top last:border-0">
                <td className="py-2 pr-2"><div className="font-mono font-bold">{line.cpt}</div><div className="text-[11px] text-[var(--xifin-muted)]">{line.description}</div></td>
                <td className="py-2 pr-2 text-right tabular-nums">{asMoney(line.billed)}</td>
                <td className="py-2 pr-2 text-right tabular-nums">{asMoney(line.allowed)}</td>
                <td className="py-2 pr-2 text-right tabular-nums">{asMoney(line.paid)}</td>
                <td className="py-2 pr-2">{line.adjustmentCodes}</td>
                <td className={`py-2 font-mono text-[12px] font-semibold ${line.engineAction === 'no_action' ? 'text-[var(--xifin-muted)]' : 'text-[var(--xifin-blue)]'}`}>{line.engineAction}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Recommendation() {
  const { recommendation } = EXAMPLE_CLAIM;
  return (
    <div className="flex flex-col gap-3">
      <div className="rounded-xl border border-[var(--xifin-border)] bg-[var(--xifin-soft)] p-4">
        <div className="flex items-center gap-2 text-lg font-extrabold"><span className="text-[var(--xifin-blue)]">✦</span>{recommendation.actionName} · {asMoney(recommendation.amount)}</div>
        <div className="mt-1 text-xs font-semibold text-[var(--xifin-muted)]">Rule-based  ·  Queue: <span className="font-mono">{recommendation.routingQueue}</span></div>
        <p className="mt-3 text-sm">{recommendation.explanation}</p>
        <p className="mt-2 text-xs italic text-[var(--xifin-muted)]">Engine reason: “{recommendation.engineReason}”</p>
      </div>
      <div className="rounded-xl border border-[var(--xifin-border)] p-3 text-sm">
        <div className="mb-1.5 flex items-center gap-2 text-xs font-bold uppercase text-[var(--xifin-muted)]"><ListChecks size={15} /> Rules that fired</div>
        <ol className="list-decimal space-y-1 pl-5">{recommendation.rulesFired.map((rule) => <li key={rule.label}>{rule.label}: {rule.text} → {rule.action}</li>)}</ol>
      </div>
    </div>
  );
}
