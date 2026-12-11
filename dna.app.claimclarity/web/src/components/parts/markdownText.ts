import { onceOk } from '../../lib/onceOk';

export type MathPlugin = typeof import('./mathPlugin').mathPlugin;
let mathPlugin: MathPlugin | null = null;
export const currentMath = (): MathPlugin | null => mathPlugin;
export const loadMath: () => Promise<MathPlugin> = onceOk(() => import('./mathPlugin').then((m) => (mathPlugin = m.mathPlugin)));
export function mayContainMath(protectedText: string): boolean {
  return /(^|[^\\])\$(?!\s*$)|\\\(|\\\[/.test(protectedText);
}
const CODE_SPAN = /```[\s\S]*?```|`[^`\n]+`|```[\s\S]*$/g;

const ONE_LINE_DISPLAY = /^([ \t]*)\$\$(?!\$)([^\n]*?[^\\\n])\$\$[ \t]*$/gm;
export function displayMath(prose: string): string {
  return prose.replace(ONE_LINE_DISPLAY, (_m, indent: string, body: string) => `${indent}$$\n${indent}${body.trim()}\n${indent}$$`);
}

export function protectCurrency(markdown: string): string {
  const escape = (prose: string) => displayMath(prose).replace(/(^|[^\\])\$(?=\d)/g, '$1\\$');
  let out = '';
  let last = 0;
  for (const match of markdown.matchAll(CODE_SPAN)) {
    const start = match.index ?? 0;
    out += escape(markdown.slice(last, start));
    out += match[0];
    last = start + match[0].length;
  }
  return out + escape(markdown.slice(last));
}

const TAIL_MARKER = /(^|[\s([{>])(\*{1,3}|_{1,3}|~{1,2})$/;
const RULE_CELL = /^\s*:?-{3,}:?\s*$/;
const PARTIAL_RULE = /^\s*\|?(\s*:?-*:?\s*\|?)*\s*$/;
const splitCells = (line: string) => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|');

function openDisplayMath(markdown: string): number {
  let at = -1;
  let pos = 0;
  for (const line of markdown.split('\n')) {
    const t = line.trim();
    if (t.startsWith('$$')) {
      const oneLine = t.length > 4 && t.endsWith('$$');
      if (at < 0 && !oneLine) at = pos;
      else if (at >= 0 && (t === '$$' || t.endsWith('$$'))) at = -1;
    } else if (at >= 0 && t.endsWith('$$')) at = -1;
    pos += line.length + 1;
  }
  if (at < 0 || markdown.slice(at).includes('\n\n')) return -1;
  return at;
}

function groupsAfter(tex: string, at: number): number {
  let n = 0;
  let i = at;
  for (;;) {
    while (i < tex.length && /\s/.test(tex[i])) i++;
    if (tex[i] !== '{') return i >= tex.length ? n : 99;
    let depth = 0;
    for (; i < tex.length; i++) {
      if (tex[i] === '\\') { i++; continue; }
      if (tex[i] === '{') depth++;
      else if (tex[i] === '}' && --depth === 0) break;
    }
    if (depth !== 0) return n;
    n++;
    i++;
  }
}

export function completeTex(tex: string): string {
  if ((tex.match(/\\begin\{/g)?.length ?? 0) > (tex.match(/\\end\{/g)?.length ?? 0)) return '';
  let depth = 0;
  let safe = 0;
  for (let i = 0; i < tex.length; i++) {
    const c = tex[i];
    if (c === '\\') { i++; continue; }
    if (c === '{') depth++;
    else if (c === '}') depth = Math.max(0, depth - 1);
    if (depth === 0 && (c === '}' || /\s/.test(c))) safe = i + 1;
  }
  let out = depth === 0 ? tex : tex.slice(0, safe);
  while ((out.match(/\\left(?![a-zA-Z])/g)?.length ?? 0) > (out.match(/\\right(?![a-zA-Z])/g)?.length ?? 0)) out = out.slice(0, out.lastIndexOf('\\left'));
  if (/\\[a-zA-Z]*$/.test(out)) out = out.replace(/\\[a-zA-Z]*$/, '');
  out = out.replace(/(\s|\^|_|&|\\\\)+$/, (m) => (/[\^_&\\]/.test(m) ? '' : m));
  for (let changed = true; changed;) {
    changed = false;
    const re = /\\(d?frac|tfrac|binom|sqrt|text|mathrm|mathbf|operatorname|overline|underline|hat|bar|vec)(?![a-zA-Z])/g;
    let m: RegExpExecArray | null;
    let cut = -1;
    while ((m = re.exec(out))) {
      const need = /frac|binom/.test(m[1]) ? 2 : 1;
      if (groupsAfter(out, m.index + m[0].length) < need) { cut = m.index; break; }
    }
    if (cut >= 0) { out = out.slice(0, cut); changed = true; }
  }
  return out;
}

export function repairStreamingTail(markdown: string): string {
  const fences = markdown.match(/^[ \t]*(```|~~~)/gm)?.length ?? 0;
  if (fences % 2 === 1) return markdown;
  const open = openDisplayMath(markdown);
  if (open >= 0) {
    const tex = completeTex(markdown.slice(open).replace(/^\s*\$\$/, ''));
    return tex.trim() ? `${markdown.slice(0, open)}$$${tex}` : markdown.slice(0, open);
  }
  const nl = markdown.lastIndexOf('\n');
  const last = markdown.slice(nl + 1);
  let head = markdown.slice(0, nl + 1);
  const m = TAIL_MARKER.exec(last);
  if (m) return head + last.slice(0, last.length - m[2].length);
  if (nl < 0 || !last.trim() || !PARTIAL_RULE.test(last) || !/[-|]/.test(last)) return markdown;
  const prevNl = markdown.lastIndexOf('\n', nl - 1);
  const header = markdown.slice(prevNl + 1, nl);
  const beforeHeader = prevNl < 0 ? '' : markdown.slice(markdown.lastIndexOf('\n', prevNl - 1) + 1, prevNl);
  if (!header.includes('|') || beforeHeader.includes('|')) return markdown;
  const n = splitCells(header).length;
  const typed = splitCells(last);
  const cells = Array.from({ length: n }, (_, i) => (typed[i] && RULE_CELL.test(typed[i]) ? typed[i].trim() : '---'));
  head = markdown.slice(0, nl + 1);
  return `${head}| ${cells.join(' | ')} |\n`;
}
