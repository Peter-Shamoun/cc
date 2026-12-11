export function bootShellHtml(html, themeInit) {
  const src = themeInit.trim();
  if (/<\/script/i.test(src)) throw new Error('theme-init.js must not contain </script');
  const nonce = /<script[^>]*\snonce="([^"]+)"/.exec(html)?.[1];
  if (!/<script src="\/theme-init\.js"[^>]*><\/script>/.test(html)) throw new Error('boot shell: <script src="/theme-init.js"> not found');
  let out = html.replace(/<script src="\/theme-init\.js"[^>]*><\/script>/, () => `<script${nonce ? ` nonce="${nonce}"` : ''}>${src}</script>`);
  const sheets = [];
  out = out.replace(/\s*<link rel="stylesheet"[^>]*>/g, (m) => { sheets.push(m.trim()); return ''; });
  if (sheets.length) out = out.replace(/\s*<\/body>/, () => `\n    ${sheets.join('\n    ')}\n  </body>`);
  return out;
}
