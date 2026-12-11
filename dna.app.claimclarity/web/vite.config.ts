/// <reference types="vitest/config" />
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import fs from 'node:fs';
import path from 'node:path';
import { NONCE_PLACEHOLDER, newNonce, securityHeaders } from './src/security/headers.ts';
import { bootShellHtml } from './scripts/boot_shell.mjs';

function bootShellPlugin(root: string): Plugin {
  return {
    name: 'claimclarity-boot-shell',
    transformIndexHtml: { order: 'post', handler: (html) => bootShellHtml(html, fs.readFileSync(path.join(root, 'public/theme-init.js'), 'utf8')) },
  };
}

const env = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env ?? {};

function securityHeadersPlugin(devNonce: string): Plugin {
  return {
    name: 'claimclarity-security-headers',
    configureServer(server) {
      server.middlewares.use((_req, res, next) => {
        for (const [k, v] of Object.entries(securityHeaders(devNonce, { dev: true }))) res.setHeader(k, v);
        next();
      });
    },
    configurePreviewServer(server) {
      const dist = path.resolve(server.config.root, server.config.build.outDir);
      server.middlewares.use((req, res, next) => {
        const url = (req.url ?? '/').split('?')[0];
        const isAsset = url.startsWith('/assets/');
        const isHtml = !isAsset && (url === '/' || url.endsWith('.html') || !path.extname(url));
        const nonce = newNonce();
        for (const [k, v] of Object.entries(securityHeaders(nonce, { noStore: !isAsset }))) res.setHeader(k, v);
        if (isAsset) {
          const file = path.join(dist, decodeURIComponent(url));
          if (!file.startsWith(dist + path.sep) || !fs.existsSync(file)) {
            res.statusCode = 404;
            res.setHeader('Cache-Control', 'no-store');
            res.setHeader('Content-Type', 'text/plain; charset=utf-8');
            res.end(req.method === 'HEAD' ? undefined : 'Not found');
            return;
          }
          res.setHeader('Cache-Control', 'public, max-age=31536000, immutable');
        }
        if (isHtml && (req.method === 'GET' || req.method === 'HEAD') && !url.startsWith('/api/')) {
          const html = fs.readFileSync(path.join(dist, 'index.html'), 'utf8').split(NONCE_PLACEHOLDER).join(nonce);
          res.setHeader('Content-Type', 'text/html; charset=utf-8');
          res.end(req.method === 'HEAD' ? undefined : html);
          return;
        }
        next();
      });
    },
  };
}

function demoSeamPlugin(wanted: boolean): Plugin {
  const real = path.resolve(path.dirname(new URL(import.meta.url).pathname), 'src/demo/seam.ts');
  const enabled = wanted && fs.existsSync(real);
  return {
    name: 'claimclarity-demo-seam',
    enforce: 'pre',
    resolveId(source) {
      return enabled && /(^|\/)demoSeam$/.test(source) ? real : null;
    },
  };
}

export default defineConfig(({ command, mode }) => {
  const demoToken = env.VITE_ANALYST_DEMO_TOKEN;
  if (command === 'build' && demoToken && !/^demo:[a-z0-9_]{2,40}:[A-Za-z0-9_.@+-]{1,80}$/.test(demoToken)) {
    throw new Error('VITE_ANALYST_DEMO_TOKEN is not a demo token; refusing to bake a credential into the bundle');
  }
  const devNonce = newNonce();
  const api = env.CLAIMCLARITY_API_URL ?? 'http://127.0.0.1:8787';
  return {
    plugins: [demoSeamPlugin(mode === 'mock' || !!env.VITEST), react(), tailwindcss(), securityHeadersPlugin(devNonce), bootShellPlugin(path.dirname(new URL(import.meta.url).pathname))],
    html: { cspNonce: command === 'serve' && !env.CLAIMCLARITY_PREVIEW ? devNonce : NONCE_PLACEHOLDER },
    server: { port: 5173, host: '127.0.0.1', proxy: { '/api': { target: api, changeOrigin: true } } },
    preview: { host: '127.0.0.1', proxy: { '/api': { target: api, changeOrigin: true } } },
    build: { chunkSizeWarningLimit: 4000 },
    test: {
      environment: 'jsdom',
      testTimeout: 20000,
      setupFiles: ['./src/test/setup.ts'],
      include: ['src/**/*.test.{ts,tsx}', 'tests/**/*.test.{ts,tsx}'],
    },
  };
});
