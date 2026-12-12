import { Highlighter, Lightbulb, MessageCircle, NotebookPen, PenLine, Trash2, X } from 'lucide-react';
import { useLayoutEffect, useRef, useState } from 'react';
import type { StudyAPI, TutorReply } from '../../api/study';
import { StudyMarkdown, useStudyAction } from '../study/StudyControls';
import { colors, type Color } from './highlights';

export function SelectionToolbar({ selection, explain, chat, addNote, highlight, close }: {
  selection?: { bounds: DOMRect }; explain: () => void; chat: () => void; addNote: () => void;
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

export function AnnotationsDrawer({ items, open, close, jump, remove, pdf = false, retry }: {
  items: { id: number; text: string; color: string; page?: number }[];
  open: boolean; close: () => void; jump: (id: number) => void; remove: (id: number) => void;
  pdf?: boolean; retry?: () => void;
}) {
  return <section className={'ann-drawer' + (open ? ' open' : '')} id="ann-drawer" inert={!open} aria-hidden={!open}
    aria-labelledby="annotations-title">
    <div className="ann-drawer-header">
      <span className="ann-drawer-title" id="annotations-title"><PenLine size={14} aria-hidden="true" />Annotations</span>
      <button type="button" className="tb-btn" aria-label="Close annotations" onClick={close}><X aria-hidden="true" /></button>
    </div>
    <div className="ann-drawer-body">
      {retry && <button type="button" className="save-btn" onClick={retry}>Retry saving highlights</button>}
      {items.length ? <>
        <span className="ann-count-lbl">{items.length} annotation{items.length === 1 ? '' : 's'}</span>
        {items.map(item => <div className="ann-card" data-color={item.color} key={item.id}>
          <button type="button" className="ann-text" title="Jump to highlight" onClick={() => jump(item.id)}>
            {pdf && item.text.length > 120 ? item.text.slice(0, 120) + '…' : item.text}
          </button>
          <div className="ann-footer">
            <span className="ann-color-badge">{item.color}{item.page ? ' · p.' + item.page : ''}</span>
            <button type="button" className="ann-del" aria-label="Remove highlight" title="Remove highlight"
              onClick={() => remove(item.id)}><Trash2 aria-hidden="true" /></button>
          </div>
        </div>)}
      </> : <div className="ann-empty">
        <Highlighter aria-hidden="true" /><div>No annotations yet</div>
        <div className="ann-empty-hint">{pdf ? 'Select text in the PDF and click Highlight' : 'Select text → Highlight'}</div>
      </div>}
    </div>
  </section>;
}

export function useReaderExplanation(api: StudyAPI) {
  const [open, setOpen] = useState(false);
  const [reply, setReply] = useState<TutorReply>();
  const { busy, run } = useStudyAction(result => setReply({ result }));
  function explain(text: string) {
    if (busy) return;
    setReply(undefined);
    setOpen(true);
    void run(async () => setReply(await api.post<TutorReply>('text_explain', { text })));
  }
  return { open, reply, explain, close: () => setOpen(false) };
}

export function ReaderExplanation({ open, reply, close }: ReturnType<typeof useReaderExplanation>) {
  return <section className={'explain-overlay' + (open ? ' open' : '')} inert={!open} aria-hidden={!open}
    aria-labelledby="explain-heading">
    <div className="explain-header">
      <span id="explain-heading"><Lightbulb aria-hidden="true" />Explanation</span>
      <button type="button" className="tb-btn" aria-label="Close explanation" onClick={close}><X aria-hidden="true" /></button>
    </div>
    <div className="explain-body" aria-live="polite">
      {reply ? <StudyMarkdown id="explain-text" className="" html={reply.result_html} text={reply.result} /> : 'Explaining…'}
    </div>
  </section>;
}
