import { Highlighter, Lightbulb, MessageCircle, NotebookPen, PenLine, Trash2, X } from 'lucide-react';
import { useLayoutEffect, useRef } from 'react';
import { colors, type Color, type Highlight, type Selection } from './highlights';

export function SelectionToolbar({ selection, explain, chat, addNote, highlight, close }: {
  selection?: Selection; explain: () => void; chat: () => void; addNote: () => void;
  highlight: (color: Color) => void; close: () => void;
}) {
  const bar = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const element = bar.current;
    if (!selection || !element) return;
    const { bounds } = selection;
    const width = element.offsetWidth;
    const height = element.offsetHeight;
    const maxLeft = window.innerWidth - width - 8;
    element.style.left = Math.max(8, Math.min(maxLeft, bounds.left + bounds.width / 2 - width / 2)) + 'px';
    const top = bounds.top - height >= 8 ? bounds.top - height : bounds.bottom + 16;
    element.style.top = Math.max(16, Math.min(window.innerHeight - height, top)) + 'px';
  }, [selection]);

  if (!selection) return null;
  return <div id="sel-toolbar" className="sel-toolbar visible" ref={bar} role="group" aria-label="Selected text"
    onMouseDown={event => event.preventDefault()} onKeyDown={event => {
      if (event.key === 'Escape') { event.preventDefault(); close(); }
    }}>
    <button type="button" className="sel-btn" onClick={explain}><Lightbulb aria-hidden="true" />Explain</button>
    <button type="button" className="sel-btn" onClick={chat}><MessageCircle aria-hidden="true" />Chat</button>
    <button type="button" className="sel-btn" onClick={addNote}><NotebookPen aria-hidden="true" />Add to notes</button>
    <div className="sel-sep" />
    <div className="color-dots">
      {(Object.keys(colors) as Color[]).map(color => <button type="button" className="cdot" key={color}
        title={colors[color].label} aria-label={colors[color].label}
        style={{ background: colors[color].fill }} onClick={() => highlight(color)} />)}
    </div>
  </div>;
}

export function AnnotationsDrawer({ items, open, close, jump, remove }: {
  items: Highlight[]; open: boolean; close: () => void; jump: (id: number) => void; remove: (id: number) => void;
}) {
  return <section className={'ann-drawer' + (open ? ' open' : '')} id="ann-drawer" inert={!open} aria-hidden={!open}
    aria-labelledby="annotations-title">
    <div className="ann-drawer-header">
      <span className="ann-drawer-title" id="annotations-title"><PenLine size={14} aria-hidden="true" />Annotations</span>
      <button type="button" className="tb-btn" aria-label="Close annotations" onClick={close}><X aria-hidden="true" /></button>
    </div>
    <div className="ann-drawer-body">
      {items.length ? <>
        <span className="ann-count-lbl">{items.length} annotation{items.length === 1 ? '' : 's'}</span>
        {items.map(item => <div className="ann-card" data-color={item.color} key={item.id}>
          <button type="button" className="ann-text" title="Jump to highlight" onClick={() => jump(item.id)}>{item.text}</button>
          <div className="ann-footer">
            <span className="ann-color-badge">{item.color}</span>
            <button type="button" className="ann-del" aria-label="Remove highlight" title="Remove highlight"
              onClick={() => remove(item.id)}><Trash2 aria-hidden="true" /></button>
          </div>
        </div>)}
      </> : <div className="ann-empty">
        <Highlighter aria-hidden="true" /><div>No annotations yet</div>
        <div className="ann-empty-hint">Select text → Highlight</div>
      </div>}
    </div>
  </section>;
}
