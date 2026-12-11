import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { NextBestActionPage } from './NextBestActionPage';
import { EXAMPLE_CLAIM, namesExampleClaim } from './nextBestActionExample';

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

const lookUp = (typed: string) => {
  fireEvent.change(screen.getByRole('textbox', { name: 'Claim number' }), { target: { value: typed } });
  fireEvent.click(screen.getByRole('button', { name: /Get next best action/ }));
  expect(screen.getAllByRole('status').map((s) => s.textContent).join(' ')).toMatch(/Working out the next best action/);
  act(() => { vi.runAllTimers(); });
};

describe('Next Best Action page', () => {
  it('a typed claim number loads the example: per-line engine actions and Bill Patient', () => {
    render(<NextBestActionPage />);
    expect(screen.getByText('No claim loaded yet.')).toBeTruthy();
    lookUp('Claim 000000');
    expect(screen.getByText(/Bill Patient · \$20\.00/)).toBeTruthy();
    expect(screen.getAllByText('no_action')).toHaveLength(3);
    expect(screen.getByText('bill_patient')).toBeTruthy();
  });

  it('another number says no recommendation is loaded', () => {
    render(<NextBestActionPage />);
    lookUp('58533999');
    expect(screen.getByRole('status').textContent).toMatch(/No recommendation is loaded/);
  });

  it('line figures add up to the claim totals', () => {
    const sum = (key: 'billed' | 'paid' | 'contractualAdjustment' | 'patientResponsibility') =>
      Math.round(EXAMPLE_CLAIM.lines.reduce((total, line) => total + line[key], 0) * 100) / 100;
    expect([sum('billed'), sum('paid'), sum('contractualAdjustment'), sum('patientResponsibility')]).toEqual([260, 45, 195, 20]);
    expect(namesExampleClaim('000000')).toBe(true);
    expect(namesExampleClaim('1000000')).toBe(false);
  });
});
