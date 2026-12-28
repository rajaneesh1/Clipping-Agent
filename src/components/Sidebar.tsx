import {
  CalendarDays,
  Cpu,
  FileVideo,
  Film,
  History,
  Scissors,
  X,
} from 'lucide-react';
import type { NavSection } from '../types/clipagent';

interface SidebarProps {
  active: NavSection;
  onSelect: (section: NavSection) => void;
  activeJobCount: number;
  videoCount: number;
  clipCount: number;
  runtimeLabel: string;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

interface NavItem {
  id: NavSection;
  label: string;
  icon: typeof FileVideo;
  phaseNote?: string;
}

const NAV_ITEMS: NavItem[] = [
  { id: 'library', label: 'Ingest & Library', icon: FileVideo },
  { id: 'jobs', label: 'Processing Queue', icon: History },
  { id: 'clips', label: 'Clips Gallery', icon: Scissors },
  { id: 'publishing', label: 'Publish & Calendar', icon: CalendarDays, phaseNote: 'Phase 5' },
  { id: 'settings', label: 'System & Settings', icon: Cpu },
];

export function Sidebar({
  active,
  onSelect,
  activeJobCount,
  videoCount,
  clipCount,
  runtimeLabel,
  mobileOpen,
  onCloseMobile,
}: SidebarProps) {
  const handleSelect = (id: NavSection) => {
    onSelect(id);
    onCloseMobile();
  };

  const content = (
    <aside className="flex h-full w-64 flex-col border-r border-slate-200 dark:border-[#232732] bg-white dark:bg-[#13161C]">
      <div className="flex h-14 items-center justify-between px-5 border-b border-slate-200 dark:border-[#232732]">
        <button
          type="button"
          onClick={() => handleSelect('library')}
          className="flex items-center gap-2.5 text-left whitespace-nowrap shrink-0"
        >
          <Film className="h-5 w-5 text-blue-600 dark:text-blue-400 shrink-0" aria-hidden="true" />
          <span className="font-display text-[17px] font-bold tracking-tight text-slate-900 dark:text-slate-100">
            ClipAgent AI
          </span>
        </button>
        <button
          type="button"
          onClick={onCloseMobile}
          aria-label="Close navigation menu"
          className="lg:hidden p-1.5 text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 rounded-md"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <nav className="flex-1 px-3 py-4 space-y-1" aria-label="Primary navigation">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const isActive = active === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => handleSelect(item.id)}
              aria-current={isActive ? 'page' : undefined}
              className={`w-full flex items-center justify-between gap-2 px-3 py-2.5 rounded-lg text-[13.5px] font-medium transition-colors whitespace-nowrap shrink-0 ${
                isActive
                  ? 'bg-blue-50 text-blue-700 dark:bg-blue-500/12 dark:text-blue-300'
                  : 'text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-[#1B1F28] hover:text-slate-900 dark:hover:text-slate-100'
              }`}
            >
              <span className="flex items-center gap-2.5 min-w-0">
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span className="truncate">{item.label}</span>
              </span>
              {item.id === 'library' && videoCount > 0 && (
                <span className="font-mono text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
                  {videoCount}
                </span>
              )}
              {item.id === 'clips' && clipCount > 0 && (
                <span className="font-mono text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
                  {clipCount}
                </span>
              )}
              {item.id === 'jobs' && activeJobCount > 0 && (
                <span className="font-mono text-[11px] tabular-nums text-blue-700 dark:text-blue-300">
                  {activeJobCount} active
                </span>
              )}
              {item.phaseNote && (
                <span className="text-[11px] font-normal text-slate-400 dark:text-slate-500">
                  {item.phaseNote}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      <div className="px-5 py-4 border-t border-slate-200 dark:border-[#232732] text-xs text-slate-500 dark:text-slate-400 space-y-1">
        <div className="font-medium text-slate-700 dark:text-slate-300">Local-First Studio</div>
        <div className="flex items-center gap-1.5 text-[11.5px]">
          <span>{runtimeLabel === 'python-fastapi' ? 'FastAPI + SQLite' : 'Preview Bridge'}</span>
          <span aria-hidden="true">·</span>
          <span>No paid APIs</span>
        </div>
      </div>
    </aside>
  );

  return (
    <>
      <div className="hidden lg:block lg:shrink-0 lg:sticky lg:top-0 lg:h-screen">{content}</div>
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <button
            type="button"
            aria-label="Close overlay"
            className="fixed inset-0 bg-black/60"
            onClick={onCloseMobile}
          />
          <div className="relative z-10 h-full">{content}</div>
        </div>
      )}
    </>
  );
}
