import { describe, expect, it } from 'vitest';
import { csvFilename } from './csv';
import vectors from './csvFilename.vectors.json';

describe('csvFilename shared vectors', () => {
  it.each(vectors)('$title -> $name', ({ title, date, name }) => {
    expect(csvFilename(title ?? undefined, new Date(date))).toBe(name);
  });
});
