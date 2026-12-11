import { memo, useEffect, useState, type ReactNode } from 'react';
import { defaultRehypePlugins, Streamdown } from 'streamdown';
import ReactMarkdown from 'react-markdown';
import clsx from 'clsx';
import { CodeBlock } from './CodeBlock';
import { safeHref } from '../../render/safeHref';
import { currentMath, loadMath, mayContainMath, protectCurrency, repairStreamingTail, type MathPlugin } from './markdownText';
import 'streamdown/styles.css';

function useMath(protectedText: string): MathPlugin | null {
  const need = !currentMath() && mayContainMath(protectedText);
  const [plugin, setPlugin] = useState<MathPlugin | null>(currentMath);
  useEffect(() => {
    if (!need) return;
    let alive = true;
    loadMath().then((p) => { if (alive) setPlugin(p); }).catch(() => undefined);
    return () => { alive = false; };
  }, [need]);
  return plugin ?? currentMath();
}

const rehypePlugins = [defaultRehypePlugins.sanitize, defaultRehypePlugins.harden];

const STREAM_ANIMATION = { animation: 'fadeIn', duration: 160, easing: 'ease-out', sep: 'word', stagger: 8, maxBacklogMs: 160 } as const;

function textContent(node: ReactNode): string {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textContent).join('');
  return '';
}

export const MarkdownImpl = memo(function MarkdownImpl({ text, streaming }: { text: string; streaming?: boolean }) {
  const source = protectCurrency(streaming ? repairStreamingTail(text) : text);
  const math = useMath(source);
  return (
    <div
      className={clsx('prose-chat', streaming && 'streaming-caret')}
      data-testid="markdown"
      style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', maxWidth: '100%', minWidth: 0, unicodeBidi: 'isolate' }}
    >
      <Streamdown
        mode={streaming ? 'streaming' : 'static'}
        dir="auto"
        isAnimating={!!streaming}
        animated={streaming ? STREAM_ANIMATION : false}
        parseIncompleteMarkdown
        controls={false}
        plugins={math ? { math } : undefined}
        rehypePlugins={rehypePlugins}
        components={{
          img: ({ alt }) => <span className="text-fg-subtle">[image: {alt}]</span>,
          a: ({ href, children }) => {
            const safe = safeHref(href);
            if (!safe) return <span>{children}</span>;
            return (
              <a href={safe} target="_blank" rel="noopener noreferrer nofollow">
                {children}
              </a>
            );
          },
          input: ({ type, checked }) =>
            type === 'checkbox' ? <input type="checkbox" checked={!!checked} disabled readOnly /> : null,
          code({ className, children }) {
            const languageClass = typeof className === 'string' ? className : '';
            const m = /language-(\w+)/.exec(languageClass);
            const t = textContent(children);
            if (m || t.includes('\n')) return <CodeBlock code={t.replace(/\n$/, '')} language={m?.[1] ?? 'text'} />;
            return <code>{children}</code>;
          },
          pre: ({ children }) => <>{children}</>,
          table: ({ children }) => (
            <div className="overflow-x-auto max-w-full">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {source}
      </Streamdown>
    </div>
  );
});

export const InlineImpl = ({ text }: { text: string }) => (
  <ReactMarkdown allowedElements={['p', 'strong', 'em', 'code', 'a']} unwrapDisallowed components={{ p: ({ children }) => <>{children}</> }}>
    {text}
  </ReactMarkdown>
);
