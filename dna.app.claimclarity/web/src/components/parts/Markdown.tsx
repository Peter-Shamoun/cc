import { onceOk } from '../../lib/onceOk';
import { memo, useEffect, useState } from 'react';
import clsx from 'clsx';
import { usePacedText } from '../../lib/pacedText';

export { displayMath, loadMath, mayContainMath } from './markdownText';

type Impl = typeof import('./MarkdownImpl');
let impl: Impl | null = null;
export const preloadMarkdown: () => Promise<Impl> = onceOk(() => import('./MarkdownImpl').then((m) => (impl = m)));

function useImpl(): Impl | null {
  const [m, setM] = useState<Impl | null>(impl);
  useEffect(() => {
    if (m) return;
    let alive = true;
    preloadMarkdown().then((x) => { if (alive) setM(x); }).catch(() => undefined);
    return () => { alive = false; };
  }, [m]);
  return m ?? impl;
}

const BOX = { overflowWrap: 'anywhere', wordBreak: 'break-word', maxWidth: '100%', minWidth: 0, unicodeBidi: 'isolate' } as const;

export const Markdown = memo(function Markdown({ text: full, streaming: open, paced, liveTurn }: { text: string; streaming?: boolean; paced?: boolean; liveTurn?: boolean }) {
  const m = useImpl();
  const { shown: text, pending } = usePacedText(full, !!open && !!paced, !!paced && !!liveTurn);
  const streaming = !!open || pending;
  if (m) return <m.MarkdownImpl text={text} streaming={streaming} />;
  return (
    <div className={clsx('prose-chat', streaming && 'streaming-caret')} data-testid="markdown" data-pending="" dir="auto" style={BOX}>
      <p className="whitespace-pre-wrap">{text}</p>
    </div>
  );
});

export function Inline({ text }: { text: string }) {
  const m = useImpl();
  return m ? <m.InlineImpl text={text} /> : <>{text}</>;
}
