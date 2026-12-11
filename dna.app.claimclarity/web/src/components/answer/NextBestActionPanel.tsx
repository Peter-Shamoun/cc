import { EXAMPLE_CLAIM, asMoney } from '../../nextBestAction/nextBestActionExample';

const NAVY = 'text-blue-800 dark:text-blue-300';
const LABEL = 'text-[10px] font-semibold uppercase tracking-[0.08em]';
const { claimId, summary, paymentHistory, lines, recommendation } = EXAMPLE_CLAIM;

function ActionPill({ action }: { action: string }) {
  const act = action !== 'no_action';
  return (
    <span className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[10.5px] font-semibold ${act ? 'bg-blue-700/10 text-blue-800 dark:text-blue-300' : 'bg-muted text-fg-muted'}`}>
      <span className={`size-1.5 rounded-full ${act ? 'bg-blue-700' : 'bg-fg-subtle'}`} aria-hidden />{action}
    </span>
  );
}

export function NextBestActionPanel() {
  return (
    <section aria-label={`Next Best Action for claim ${claimId}`} data-testid="nba-panel"
      className="@container relative left-1/2 mt-6 w-full -translate-x-1/2 font-sans text-sm md:w-[min(72rem,calc(100vw-22rem))] motion-safe:animate-[claimclarity-fade_200ms_ease-out]">
      <header className="flex items-center justify-between gap-3 px-1 py-3">
        <div>
          <h3 className="text-[13px] font-semibold text-fg">Next Best Action</h3>
          <p className="mt-0.5 text-[11px] text-fg-muted">Rule-based recommendations for a claim: the action for each line, why, and the work queue it routes to.</p>
        </div>
        <span className="shrink-0 font-mono text-[11px] text-fg-muted">{claimId}</span>
      </header>

      <div className="grid @2xl:grid-cols-[minmax(0,1fr)_18rem]">
        <div className="flex min-w-0 flex-col gap-4 p-4">
          <div className="flex gap-2.5">
            <div className="flex min-w-0 flex-1 flex-col gap-3">
              <div className="rounded-xl bg-bg p-4 shadow-sm">
                <p className={`${LABEL} ${NAVY}`}>Recommended next action</p>
                <h4 className="mt-2 text-[19px] font-bold leading-tight tracking-[-0.01em] text-fg">{recommendation.actionName} · {asMoney(recommendation.amount)}</h4>
                <p className="mt-1 text-xs text-fg-muted">Rule-based · Queue: <span className="font-mono">{recommendation.routingQueue}</span></p>
                <p className="mt-3 text-[13px] leading-relaxed text-fg-muted">{recommendation.explanation}</p>
                <p className="mt-3 text-xs leading-relaxed text-fg-muted"><span className="font-semibold text-fg">Engine reason:</span> “{recommendation.engineReason}”</p>
              </div>

              <div className="overflow-hidden rounded-xl bg-bg shadow-sm">
                <h4 className="px-4 py-3 text-[13px] font-bold text-fg">Line-level next best actions</h4>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="text-[10px] font-semibold uppercase tracking-[0.06em] text-fg-subtle">
                        <th className="px-4 py-2 font-semibold">CPT</th>
                        <th className="px-2 py-2 text-right font-semibold">Billed</th>
                        <th className="px-2 py-2 text-right font-semibold">Allowed</th>
                        <th className="px-2 py-2 text-right font-semibold">Paid</th>
                        <th className="px-2 py-2 font-semibold">Codes</th>
                        <th className="px-4 py-2 font-semibold">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {lines.map((l) => (
                        <tr key={l.cpt} className={l.engineAction === 'no_action' ? '' : 'bg-blue-700/[0.04]'}>
                          <td className="px-4 py-2.5"><span className="block font-mono font-semibold text-fg">{l.cpt}</span><span className="block text-[11px] text-fg-muted">{l.description}</span></td>
                          <td className="px-2 py-2.5 text-right tabular-nums text-fg">{asMoney(l.billed)}</td>
                          <td className="px-2 py-2.5 text-right tabular-nums text-fg">{asMoney(l.allowed)}</td>
                          <td className="px-2 py-2.5 text-right tabular-nums text-fg">{asMoney(l.paid)}</td>
                          <td className="px-2 py-2.5 font-mono text-[11px] text-fg-muted">{l.adjustmentCodes}</td>
                          <td className="px-4 py-2.5"><ActionPill action={l.engineAction} /></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </div>
        </div>

        <aside className="flex flex-col gap-6 p-4" aria-label="Claim summary">
          <div>
            <p className={`${LABEL} text-fg-subtle`}>Claim / Accession Summary</p>
            <dl className="mt-2.5 space-y-2 text-xs">
              {summary.map(({ label: k, value: v }) => <div key={k} className="flex justify-between gap-3"><dt className="text-fg-muted">{k}</dt><dd className="shrink-0 font-semibold tabular-nums text-fg">{v}</dd></div>)}
            </dl>
          </div>

          <div>
            <p className={`${LABEL} text-fg-subtle`}>Payment history</p>
            <ol className="mt-3">
              {paymentHistory.map((s, i) => (
                <li key={s.event} className="relative flex gap-3 pb-3.5 last:pb-0">
                  {i < paymentHistory.length - 1 && <span className="absolute left-[4px] top-3 h-full w-px bg-blue-700/40" aria-hidden />}
                  <span className="relative mt-1 size-[9px] shrink-0 rounded-full bg-blue-700" aria-hidden />
                  <span className="text-xs leading-tight"><span className="block font-medium text-fg">{s.event}</span><span className="text-[11px] text-fg-muted">{s.date}</span></span>
                </li>
              ))}
            </ol>
          </div>

          <div>
            <p className={`${LABEL} text-fg-subtle`}>Rules that fired</p>
            <ul className="mt-3 space-y-4">
              {recommendation.rulesFired.map((r) => (
                <li key={r.label}>
                  <p className="text-xs font-semibold text-fg">{r.label}</p>
                  <p className="mt-1 text-xs leading-snug text-fg-muted">{r.text}</p>
                  <div className="mt-1.5"><ActionPill action={r.action} /></div>
                </li>
              ))}
            </ul>
          </div>
        </aside>
      </div>
    </section>
  );
}
