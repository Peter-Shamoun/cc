export const TT_POLICY = 'claimclarity-html';

export type SafeHtml = string & { readonly __safeHtml: unique symbol };

type Policy = { createHTML(input: string): unknown };
type Rules = { createHTML(input: string): string | null };
type Factory = { createPolicy(name: string, rules: Rules): Policy };
const factory = () => (globalThis as { trustedTypes?: Factory }).trustedTypes;

let policy: Policy | null | undefined;

function mint(html: string): SafeHtml | null {
  const tt = factory();
  if (!tt) return html as SafeHtml;
  if (policy === undefined) {
    try {
      policy = tt.createPolicy(TT_POLICY, { createHTML: (s) => s });
    } catch {
      policy = null;
    }
  }
  return policy ? (policy.createHTML(html) as SafeHtml) : null;
}

export function installTrustedTypes(): void {
  const tt = factory();
  if (!tt) return;
  try {
    tt.createPolicy('default', { createHTML: (s) => (s === '' ? '' : null) });
  } catch {
  }
}

const FORBIDDEN = /<\s*\/?\s*(script|iframe|object|embed|link|meta|base|form|style|img|svg)\b|\bjavascript:|\son[a-z]+\s*=\s*["']/i;

export function shikiHtml(html: string): SafeHtml | null {
  if (!html.startsWith('<pre') || FORBIDDEN.test(html)) return null;
  return mint(html);
}

const ESC: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const escapeHtml = (v: unknown) => String(v).replace(/[&<>"']/g, (c) => ESC[c]);

function stringify(v: unknown, maxDepth: number): string {
  const seen: unknown[] = [];
  try {
    return JSON.stringify(v, function (this: unknown, _k, val: unknown) {
      if (typeof val !== 'object' || val === null) return val;
      const pos = seen.indexOf(this) + 1;
      seen.length = pos;
      if (seen.length > maxDepth) return '[Object]';
      if (seen.includes(val)) return '[Circular]';
      seen.push(val);
      return val;
    });
  } catch {
    return '[Object]';
  }
}

export function tooltipHtml(value: unknown, _valueToHtml?: unknown, maxDepth = 2): string {
  let html: string;
  if (Array.isArray(value)) {
    html = `[${value.map((v) => escapeHtml(typeof v === 'string' ? v : stringify(v, maxDepth))).join(', ')}]`;
  } else if (value && typeof value === 'object') {
    const { title, image: _image, ...rest } = value as Record<string, unknown>;
    html = title ? `<h2>${escapeHtml(title)}</h2>` : '';
    const rows = Object.entries(rest)
      .filter(([, v]) => v !== undefined)
      .map(([k, v]) => `<tr><td class="key">${escapeHtml(k)}</td><td class="value">${escapeHtml(v && typeof v === 'object' ? stringify(v, maxDepth) : v)}</td></tr>`);
    if (rows.length) html += `<table>${rows.join('')}</table>`;
    html ||= '{}';
  } else {
    html = escapeHtml(value);
  }
  return (mint(html) ?? escapeHtml('')) as string;
}

export function _resetTrustedTypes() {
  policy = undefined;
}
