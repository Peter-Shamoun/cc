import { ArrowRight, Star } from 'lucide-react';

export function NextBestActionLink({ open = false, onClick }: { open?: boolean; onClick?: () => void }) {
  return (
    <button type="button" data-testid="nba-link" onClick={onClick} aria-expanded={open}
      className="group/nba relative my-4 flex w-full items-center gap-3.5 overflow-hidden rounded-2xl border border-blue-500/30 bg-blue-500/[0.07] px-4 py-3.5 text-left font-sans shadow-[0_1px_2px_rgba(37,99,235,0.08),0_8px_24px_-12px_rgba(37,99,235,0.35)] ring-1 ring-inset ring-white/5 transition duration-200 hover:-translate-y-px hover:border-blue-500/60 hover:shadow-[0_1px_2px_rgba(37,99,235,0.12),0_12px_28px_-10px_rgba(37,99,235,0.5)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-500 motion-reduce:transition-none motion-reduce:hover:translate-y-0">
      <span aria-hidden className="pointer-events-none absolute -left-10 -top-10 size-28 rounded-full bg-blue-500/20 blur-2xl" />
      <span className="relative flex size-10 shrink-0 items-center justify-center rounded-xl bg-blue-600 text-white shadow-[0_4px_12px_-2px_rgba(37,99,235,0.6),inset_0_1px_0_rgba(255,255,255,0.25)]" aria-hidden>
        <Star size={19} fill="currentColor" />
      </span>
      <span className="relative min-w-0 flex-1">
        <span className="block text-[11px] font-semibold uppercase tracking-[0.08em] text-blue-600 dark:text-blue-400">Next Best Action</span>
        <span className="block text-[15px] font-medium leading-snug text-fg">See the recommended Next Best Action</span>
      </span>
      <span className="relative flex size-8 shrink-0 items-center justify-center rounded-full bg-blue-600 text-white transition-transform duration-200 group-hover/nba:translate-x-0.5 motion-reduce:transition-none" aria-hidden>
        <ArrowRight size={16} />
      </span>
    </button>
  );
}
