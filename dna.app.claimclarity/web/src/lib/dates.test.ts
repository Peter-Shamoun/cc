import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { localYmd } from './dates';
import { csvFilename } from './csv';
import { transcriptMarkdown } from '../shell/exportMarkdown';
import { bucket } from '../components/Sidebar';

const prevTz = process.env.TZ;
beforeAll(() => { process.env.TZ = 'America/Los_Angeles'; });
afterAll(() => { if (prevTz === undefined) delete process.env.TZ; else process.env.TZ = prevTz; });

describe('local calendar dates', () => {
  it('the TZ override is in effect', () => {
    expect(new Date('2026-10-26T05:00:00Z').getHours()).toBe(22);
  });

  it('a 10 PM Pacific Markdown export says today, not the UTC tomorrow', () => {
    const late = new Date('2026-10-26T05:00:00Z');
    expect(localYmd(late)).toBe('2026-10-25');
    expect(transcriptMarkdown('Q', [], late)).toContain('on 2026-10-25.');
  });

  it('CSV names stay on the UTC day, matching the API (shared vectors)', () => {
    expect(csvFilename('Denials by payer', new Date('2026-10-26T05:00:00Z'))).toBe('claimclarity_denials_by_payer_2026-10-26.csv');
  });
});

describe('sidebar buckets across DST', () => {
  it('the day after spring-forward: 23:30 two days ago is not "Yesterday"', () => {
    const now = new Date('2026-03-09T17:00:00Z');
    expect(bucket('2026-03-08T07:30:00Z', now)).toBe('Previous 7 days');
    expect(bucket('2026-03-08T08:30:00Z', now)).toBe('Yesterday');
    expect(bucket('2026-03-09T07:30:00Z', now)).toBe('Today');
  });

  it('the day after fall-back: 00:30 yesterday is "Yesterday" (that day had 25 h)', () => {
    const now = new Date('2026-11-02T18:00:00Z');
    expect(bucket('2026-11-01T07:30:00Z', now)).toBe('Yesterday');
    expect(bucket('2026-11-01T06:30:00Z', now)).toBe('Previous 7 days');
  });

  it('an unparseable timestamp lands in "Older", never "NaN"', () => {
    expect(bucket('not a date', new Date('2026-10-25T12:00:00Z'))).toBe('Older');
  });
});
