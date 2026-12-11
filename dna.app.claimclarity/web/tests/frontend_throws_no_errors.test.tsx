import { describe, expect, it, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import App from '../src/App';

vi.mock('../src/demo/mockAdapter', async (importOriginal) => {
  const original = await importOriginal<typeof import('../src/demo/mockAdapter')>();
  return { ...original, MockAnalystAdapter: class extends original.MockAnalystAdapter { constructor() { super(0); } } };
});
// vega-embed and shiki need a real browser; stub them in jsdom.
vi.mock('vega-embed', () => ({ default: async () => ({ view: { finalize() {}, toImageURL: async () => '' } }) }));
vi.mock('shiki', () => ({ createHighlighter: async () => ({ codeToHtml: (code: string) => `<pre>${code}</pre>` }) }));

describe('frontend', () => {
  it('renders and streams one answer without console errors, warnings or uncaught errors', async () => {
    const consoleErrors = vi.spyOn(console, 'error');
    const consoleWarnings = vi.spyOn(console, 'warn');
    const uncaughtErrors: unknown[] = [];
    window.addEventListener('error', (event) => uncaughtErrors.push(event.error));
    URL.createObjectURL = vi.fn(() => 'blob:x');
    URL.revokeObjectURL = vi.fn();

    render(<App />);
    const messageBox = screen.getByRole('textbox', { name: 'Message' });
    fireEvent.change(messageBox, { target: { value: 'Which CARC codes drive Cascade Medicaid denials?' } });
    fireEvent.keyDown(messageBox, { key: 'Enter' });
    await waitFor(() => expect(screen.getByTestId('msg-actions')).toBeInTheDocument(), { timeout: 5000 });

    expect(consoleErrors).not.toHaveBeenCalled();
    expect(consoleWarnings).not.toHaveBeenCalled();
    expect(uncaughtErrors).toEqual([]);
  });
});
