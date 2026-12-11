import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { Sidebar, SidebarRail, type SidebarProps } from './Sidebar';
import type { SignedInIdentity } from '../contract/v1.gen';

afterEach(cleanup);

const labcorpAnalyst: SignedInIdentity = {
  customer: { id: 'labcorp', name: 'Labcorp' },
  user: { email: 'analyst@labcorp.example', role: 'analyst' },
};

function renderSidebar(identity: SignedInIdentity | null) {
  const props = {
    threads: [], activeId: null, storeMode: 'ephemeral', onSelect: vi.fn(), onNew: vi.fn(), onDelete: vi.fn(), onRename: vi.fn(),
    activeWorkspace: 'claimclarity', onSelectWorkspace: vi.fn(), onCollapse: vi.fn(), onSearch: vi.fn(), onSettings: vi.fn(), onShortcuts: vi.fn(), identity,
  } as unknown as SidebarProps;
  render(<Sidebar {...props} />);
}

describe('signed-in identity in the sidebar', () => {
  it('names the customer the session is scoped to, above the signed-in user', () => {
    renderSidebar(labcorpAnalyst);
    expect(screen.getByTestId('customer-scope')).toHaveTextContent('Labcorp · data access limited to this customer');
    const account = screen.getByTestId('account-button');
    expect(account).toHaveTextContent('analyst@labcorp.example');
    expect(account).toHaveTextContent('Labcorp · analyst');
  });
  it('the offline mock has no customer badge and a placeholder account', () => {
    renderSidebar(null);
    expect(screen.queryByTestId('customer-scope')).toBeNull();
    expect(screen.getByTestId('account-button')).toHaveTextContent('Demo user');
  });
  it('the collapsed rail labels the avatar with the signed-in user', () => {
    render(<SidebarRail activeWorkspace="claimclarity" onSelectWorkspace={vi.fn()} onExpand={vi.fn()} onNew={vi.fn()} onSearch={vi.fn()} onSettings={vi.fn()} onShortcuts={vi.fn()} identity={labcorpAnalyst} />);
    expect(screen.getByTestId('rail-account')).toHaveAccessibleName('Account: analyst@labcorp.example');
  });
});
