import { BookOpen, ChevronRight, FileText, LayoutGrid, NotebookPen, PenLine, SquareCheck, X, type LucideIcon } from 'lucide-react';
import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from 'react';

export const studyTools = {
  summary: { name: 'Summary', description: 'Key points', Icon: FileText },
  quiz: { name: 'Quiz', description: 'Test yourself', Icon: SquareCheck },
  notes: { name: 'Notes', description: 'Your thoughts', Icon: NotebookPen },
  chapters: { name: 'Chapters', description: 'AI sections', Icon: BookOpen },
};
export type StudyTool = keyof typeof studyTools;
type ToolInfo = { name: string; Icon: LucideIcon; description?: string };

export function useReaderTabs<T extends string>(onSwitch: () => void) {
  const [active, setActive] = useState<T | 'learn'>('learn');
  const [opened, setOpened] = useState<T[]>([]);

  function select(id: T | 'learn') {
    setActive(id);
    onSwitch();
  }
  const show = useCallback((id: T) => {
    setOpened(previous => previous.includes(id) ? previous : [...previous, id]);
  }, []);
  function open(id: T, focusTab = true) {
    show(id);
    select(id);
    if (focusTab) requestAnimationFrame(() => document.getElementById('tab-' + id)?.focus());
  }
  function close(id: T) {
    setOpened(previous => previous.filter(tab => tab !== id));
    const next = id === active ? 'learn' : active;
    if (id === active) select(next);
    requestAnimationFrame(() => document.getElementById('tab-' + next)?.focus());
  }

  return { active, opened, select, show, open, close };
}

export function ReaderToolPanel({ id, active, children }: { id: string; active: string; children: ReactNode }) {
  return <section className={active === id ? 'rp-panel active' : 'rp-panel'} id={'panel-' + id}
    role="tabpanel" aria-labelledby={'tab-' + id} hidden={active !== id}>{children}</section>;
}

export function ReaderToolGrid<T extends string>({ tools, onOpen }: { tools: Record<T, ToolInfo>; onOpen: (id: T) => void }) {
  return <div className="home-tools">
    <div className="tool-section-label">Generate</div>
    <div className="tool-grid">
      {(Object.keys(tools) as T[]).map(id => {
        const { name, description, Icon } = tools[id];
        return description && <button type="button" className={'tool-btn t-' + id} key={id} onClick={() => onOpen(id)}>
          <span className="tool-icon"><Icon aria-hidden="true" /></span>
          <span className="tool-info"><span className="tool-name">{name}</span><span className="tool-desc">{description}</span></span>
          <span className="tool-arrow"><ChevronRight aria-hidden="true" /></span>
        </button>;
      })}
    </div>
  </div>;
}

export function ReaderToolNav<T extends string>({ items, tabs, drawerOpen, hasHighlights, openDrawer }: {
  items: Record<T, ToolInfo>; tabs: ReturnType<typeof useReaderTabs<T>>;
  drawerOpen: boolean; hasHighlights: boolean; openDrawer: () => void;
}) {
  const nav = useRef<HTMLDivElement>(null);
  const slider = useRef<HTMLDivElement>(null);
  const { active, opened, select, close } = tabs;

  useLayoutEffect(() => {
    const selected = nav.current?.querySelector<HTMLButtonElement>('[aria-selected="true"]');
    const bar = slider.current;
    if (!nav.current || !selected || !bar) return;
    const tab = selected.closest<HTMLElement>('.rp-tab-dyn') || selected;
    const position = () => {
      bar.style.left = tab.offsetLeft + 'px';
      bar.style.width = tab.offsetWidth + 'px';
    };
    position();
    const observer = new ResizeObserver(position);
    observer.observe(nav.current);
    observer.observe(tab);
    return () => observer.disconnect();
  }, [active, opened]);

  function tabProps(id: T | 'learn') {
    return {
      type: 'button' as const, role: 'tab', id: 'tab-' + id, 'aria-controls': 'panel-' + id,
      'aria-selected': active === id, tabIndex: active === id ? 0 : -1, onClick: () => select(id),
    };
  }

  return <nav className="rp-nav">
    <div className="reader-tabs" ref={nav} role="tablist" aria-label="Study tools" onKeyDown={event => {
      if (!(event.target instanceof HTMLButtonElement) || event.target.getAttribute('role') !== 'tab') return;
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
      const index = buttons.indexOf(event.target);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 :
        (index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
      event.preventDefault();
      buttons[next].focus();
      buttons[next].click();
    }}>
      <div id="rp-slider" ref={slider} aria-hidden="true" />
      <button className={active === 'learn' ? 'rp-tab active' : 'rp-tab'} {...tabProps('learn')}>
        <LayoutGrid aria-hidden="true" />Learn
      </button>
      {opened.map(id => {
        const { name, Icon } = items[id];
        return <div className="rp-tab-dyn" key={id}>
          <button className={active === id ? 'rp-tab active' : 'rp-tab'} {...tabProps(id)}>
            <Icon aria-hidden="true" style={{ color: 'var(--c-' + id + ')' }} />{name}
          </button>
          <button type="button" className="tab-close" title="Close" aria-label={'Close ' + name} onClick={() => close(id)}>
            <X aria-hidden="true" />
          </button>
        </div>;
      })}
    </div>
    <button type="button" className="ann-nav-btn" id="ann-nav-btn" aria-label="Annotations"
      aria-controls="ann-drawer" aria-expanded={drawerOpen} onClick={openDrawer}>
      <PenLine aria-hidden="true" />{hasHighlights && <span id="ann-badge" />}
    </button>
  </nav>;
}
