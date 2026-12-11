import { describe, expect, it } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const SRC = path.resolve(__dirname, '..');
const DEMO_DIR = path.join(SRC, 'demo');

function sourceFiles(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return full === DEMO_DIR ? [] : sourceFiles(full);
    return /\.(ts|tsx)$/.test(entry.name) && !/\.test\.(ts|tsx)$/.test(entry.name) ? [full] : [];
  });
}

describe('demo quarantine', () => {
  it('production code never imports from src/demo', () => {
    const offenders = sourceFiles(SRC).filter((file) => /from\s+['"][^'"]*\/demo\/|import\(\s*['"][^'"]*\/demo\//.test(fs.readFileSync(file, 'utf8')));
    expect(offenders.map((f) => path.relative(SRC, f))).toEqual([]);
  });

  it('src/demoSeam.ts (the production stub) imports no demo code', () => {
    expect(fs.readFileSync(path.join(SRC, 'demoSeam.ts'), 'utf8')).not.toMatch(/from\s+['"][^'"]*demo\//);
  });
});
