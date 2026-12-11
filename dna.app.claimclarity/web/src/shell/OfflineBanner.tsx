import { WifiOff } from 'lucide-react';

export function OfflineBanner() {
  return (
    <div role="status" data-testid="offline-banner"
      className="mx-auto mb-2 flex w-fit max-w-full items-center gap-2 rounded-full border border-line bg-elev px-3.5 py-1.5 text-[13px] text-fg-muted shadow-sm motion-safe:animate-[claimclarity-drop_180ms_ease-out]">
      <WifiOff size={14} aria-hidden className="shrink-0" />
      <span>You’re offline. Sending resumes when you reconnect.</span>
    </div>
  );
}
