import { useEffect, useRef, useState } from 'react';
import { ChevronDown, Copy, Download, Ellipsis, Keyboard, Moon, PanelLeft, Pencil, Settings, SquarePen, Sun, Trash2 } from 'lucide-react';
import { useTheme } from '../lib/theme';
import { IconButton } from '../components/ui';
import { Menu, modKey, useMenu, type MenuItem } from './primitives';

interface HeaderProps {
  showNav: boolean;
  onOpenSidebar: () => void;
  onNewChat: () => void;
  hasChat: boolean;
  onCopyMarkdown: () => void;
  onDownloadMarkdown: () => void;
  onSettings: () => void;
  onShortcuts: () => void;
  title?: string;
  onRename?: (title: string) => void;
  onDelete?: () => void;
  onDownloadJson?: () => void;
}

export function Header(p: HeaderProps) {
  const { mode, toggleMode } = useTheme();
  const more = useMenu();
  const titleMenu = useMenu();
  const [renaming, setRenaming] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const titleBtn = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (renaming) input.current?.select(); }, [renaming]);
  const endRename = (save: boolean) => {
    const v = input.current?.value.trim();
    if (save && v && v !== p.title) p.onRename?.(v);
    setRenaming(false);
    requestAnimationFrame(() => titleBtn.current?.focus());
  };
  const titleItems: MenuItem[] = [
    { label: 'Rename', icon: <Pencil size={16} />, onSelect: () => setRenaming(true) },
    { label: 'Copy as Markdown', icon: <Copy size={16} />, onSelect: p.onCopyMarkdown },
    { label: 'Export as Markdown', icon: <Download size={16} />, onSelect: p.onDownloadMarkdown },
    ...(p.onDownloadJson ? [{ label: 'Export as JSON', icon: <Download size={16} />, onSelect: p.onDownloadJson }] : []),
    ...(p.onDelete ? ['sep' as const, { label: 'Delete', icon: <Trash2 size={16} />, danger: true, onSelect: p.onDelete }] : []),
  ];
  const productName = <span className="whitespace-nowrap text-[19px] font-bold tracking-[-0.01em] text-brand-name">ClaimClarity</span>;
  const moreItems: MenuItem[] = [
    { label: 'Settings', icon: <Settings size={16} />, onSelect: p.onSettings },
    { label: 'Keyboard shortcuts', icon: <Keyboard size={16} />, onSelect: p.onShortcuts },
  ];
  return (
    <header className="@container flex h-[60px] shrink-0 items-center justify-between gap-2 px-2" data-testid="app-header">
      <div className="flex min-w-0 items-center gap-1">
        {p.showNav && (
          <>
            <IconButton label="Open sidebar" tip={`Open sidebar · ${modKey()} ⇧ S`} onClick={p.onOpenSidebar}><PanelLeft size={18} /></IconButton>
            <IconButton label="New chat" tip={`New chat · ${modKey()} ⇧ O`} onClick={p.onNewChat} className="max-sm:hidden"><SquarePen size={18} /></IconButton>
          </>
        )}
        <span className="shrink-0 px-2.5 py-1.5 text-lg" data-testid="product-name">{productName}</span>
        {p.hasChat && p.title && (
          <div className="flex min-w-0 items-center @max-[520px]:hidden" data-testid="header-title">
            <span className="mx-0.5 text-fg-subtle" aria-hidden>/</span>
            {renaming ? (
              <input ref={input} defaultValue={p.title} aria-label="Rename chat" maxLength={120}
                className="w-[min(28rem,40cqw)] min-w-0 rounded-md border border-[var(--focus)] bg-bg px-2 py-1 text-sm outline-none"
                onBlur={() => endRename(true)}
                onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); endRename(true); } if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); endRename(false); } }} />
            ) : (
              <button ref={titleBtn} type="button" onClick={titleMenu.toggle} onDoubleClick={() => setRenaming(true)} aria-haspopup="menu" aria-expanded={!!titleMenu.anchor}
                aria-label={`Chat options: ${p.title}`} title={p.title}
                className="flex min-w-0 max-w-[min(28rem,40cqw)] items-center gap-1 rounded-lg px-2 py-1.5 text-sm text-fg-muted hover:bg-hover hover:text-fg">
                <span className="truncate">{p.title}</span>
                <ChevronDown size={14} className="shrink-0 text-fg-subtle" />
              </button>
            )}
            {titleMenu.anchor && <Menu label="Chat options" anchor={titleMenu.anchor} items={titleItems} onClose={titleMenu.close} />}
          </div>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1.5 whitespace-nowrap">
        {p.showNav && (
          <IconButton label="New chat" onClick={p.onNewChat} className="sm:hidden"><SquarePen size={18} /></IconButton>
        )}
        <IconButton label={mode === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'} tip tipAt="end" onClick={toggleMode} data-testid="theme-toggle">
          {mode === 'dark' ? <Sun size={18} /> : <Moon size={18} />}
        </IconButton>
        <IconButton label="More options" tip tipAt="end" aria-haspopup="menu" aria-expanded={!!more.anchor} onClick={more.toggle}><Ellipsis size={18} /></IconButton>
        {more.anchor && <Menu label="More options" anchor={more.anchor} items={moreItems} onClose={more.close} align="end" />}
      </div>
    </header>
  );
}
