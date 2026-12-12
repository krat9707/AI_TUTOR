import 'vite/modulepreload-polyfill';
import { AlignLeft, ArrowLeft, GraduationCap, Headphones, Share2 } from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { studyApi } from '../api/study';
import { AnnotationsDrawer, ReaderExplanation, SelectionToolbar, useReaderExplanation } from '../components/reader/ReaderAnnotations';
import { ListenButton, ReaderAudio } from '../components/reader/ReaderAudio';
import { ReaderChapters, ReaderNotes, ReaderQuiz, ReaderSummary } from '../components/reader/ReaderPanels';
import { loadHighlights, readSelection, snippetBounds, withHighlights, type Color, type Selection } from '../components/reader/highlights';
import { ReaderToolGrid, ReaderToolNav, ReaderToolPanel, studyTools, useReaderTabs, type StudyTool } from '../components/reader/ReaderTools';
import { readerSource } from '../components/reader/source';
import { StudyExam } from '../components/study/StudyExam';
import '../styles/reader.css';
import '../styles/reader-audio.css';

type ReaderData = {
  sid: string; topic: string; mode: 'text' | 'audio'; audioUrl: string; source: string; summary: string; notes: string;
};

function ReaderWorkspace({ reader }: { reader: ReaderData }) {
  const [api] = useState(() => studyApi(reader.sid));
  const [draft, setDraft] = useState(reader.notes);
  const [notice, setNotice] = useState<{ text: string }>();
  const [examOpen, setExamOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const tabs = useReaderTabs<StudyTool>(() => setDrawerOpen(false));
  const [selection, setSelection] = useState<Selection>();
  const highlightKey = 'ann_' + reader.sid;
  const [highlights, setHighlights] = useState(() => loadHighlights(highlightKey));
  const [wordCount, setWordCount] = useState(0);
  const source = useMemo(() => readerSource(reader.source), [reader.source]);
  const display = useMemo(() => withHighlights(source, highlights), [source, highlights]);
  const body = useRef<HTMLDivElement>(null);
  const firstHighlight = useRef(true);
  const markToPulse = useRef<HTMLElement | null>(null);
  const pulseTimer = useRef(0);
  const explanation = useReaderExplanation(api);
  const ModeIcon = reader.mode === 'audio' ? Headphones : AlignLeft;

  function toast(text: string) { setNotice({ text }); }

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(undefined), 3000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  useEffect(() => {
    const element = body.current;
    if (!element) return;
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const current = readSelection(element, window.getSelection());
        if (current || !document.activeElement?.closest('#sel-toolbar')) setSelection(current);
      });
    };
    const reposition = () => {
      const current = readSelection(element, window.getSelection());
      setSelection(previous => previous ? current : undefined);
    };
    document.addEventListener('selectionchange', update);
    document.addEventListener('mouseup', update);
    element.addEventListener('scroll', reposition);
    window.addEventListener('resize', reposition);
    return () => {
      document.removeEventListener('selectionchange', update);
      document.removeEventListener('mouseup', update);
      element.removeEventListener('scroll', reposition);
      window.removeEventListener('resize', reposition);
      cancelAnimationFrame(frame);
      window.clearTimeout(pulseTimer.current);
    };
  }, []);

  useLayoutEffect(() => {
    setWordCount(reader.source.trim() ? (body.current?.innerText.match(/\S+/g)?.length || 0) : 0);
  }, [reader.source]);

  function closeDrawer() {
    setDrawerOpen(false);
    document.getElementById('ann-nav-btn')?.focus();
  }

  function clearSelection() {
    window.getSelection()?.removeAllRanges();
    setSelection(undefined);
  }

  function applyToSelection(action: (current: Selection) => void) {
    if (!selection) return;
    clearSelection();
    action(selection);
  }

  function saveHighlights(items: typeof highlights) {
    setHighlights(items);
    try { sessionStorage.setItem(highlightKey, JSON.stringify(items)); }
    catch { toast('Could not save highlights in this browser'); }
  }

  function addHighlight(current: Selection, color: Color) {
    const id = Math.max(Date.now(), ...highlights.map(item => item.id + 1));
    const { text, start, quote } = current;
    saveHighlights([...highlights, { id, text, color, start, quote }]);
    if (firstHighlight.current) {
      firstHighlight.current = false;
      setDrawerOpen(true);
    }
  }

  function scrollReader(bounds: DOMRect, padding: number) {
    const element = body.current;
    if (!element) return;
    element.scrollTo({
      top: element.scrollTop + bounds.top - element.getBoundingClientRect().top - padding,
      behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    });
  }

  function jumpToHighlight(id: number) {
    const element = body.current;
    const mark = element?.querySelector<HTMLElement>('mark[data-ann-id="' + id + '"]');
    if (!element || !mark) { toast('Highlight not found in text'); return; }
    scrollReader(mark.getBoundingClientRect(), element.clientHeight * 0.3);
    markToPulse.current?.classList.remove('ann-pulse');
    window.clearTimeout(pulseTimer.current);
    mark.classList.add('ann-pulse');
    markToPulse.current = mark;
    pulseTimer.current = window.setTimeout(() => mark.classList.remove('ann-pulse'), 1800);
  }

  function jumpToChapter(snippet: string) {
    const bounds = body.current && snippetBounds(body.current, snippet);
    if (bounds) scrollReader(bounds, 60);
  }

  return <>
    <div className="layout">
      <header className="topbar">
        <a href="/dashboard" className="tb-btn" title="Back" aria-label="Back to Dashboard"><ArrowLeft aria-hidden="true" /></a>
        <a href="/" className="tb-logo">Axiom</a>
        <div className="tb-sep" />
        <span className="tb-name" title={reader.topic}>{reader.topic}</span>
        <span className="tb-badge"><ModeIcon aria-hidden="true" />{reader.mode === 'audio' ? 'Audio' : 'Text'}</span>
        <div className="tb-gap" />
        <button type="button" className="exam-topbar-btn" onClick={() => setExamOpen(true)}>
          <GraduationCap aria-hidden="true" />New Exam
        </button>
        {reader.mode === 'text' && <ListenButton reader={body} toast={toast} />}
        <div className="tb-sep" />
        <button type="button" className="tb-btn" title="Share" aria-label="Share" onClick={() => toast('Share coming soon')}>
          <Share2 aria-hidden="true" />
        </button>
      </header>
      <main className="panel-left">
        <div className="reader-header">
          <span className="reader-title">{reader.topic}</span>
          <span className="reader-meta">{wordCount.toLocaleString()} words · {Math.ceil(wordCount / 200)} min read</span>
        </div>
        {reader.mode === 'audio' && <ReaderAudio url={reader.audioUrl} toast={toast} />}
        <div ref={body} className="reader-body" id="reader-body" tabIndex={0} aria-label={reader.mode === 'audio' ? 'Transcript' : 'Source text'}
          onKeyDown={event => { if (event.key === 'Escape') clearSelection(); }}
          dangerouslySetInnerHTML={{ __html: display }} />
        <SelectionToolbar selection={selection} close={clearSelection}
          explain={() => applyToSelection(({ text }) => explanation.explain(text))}
          chat={() => applyToSelection(() => toast('Chat from selection coming soon'))}
          addNote={() => applyToSelection(({ text }) => {
            setDraft(previous => (previous ? previous + '\n\n' : '') + '> ' + text);
            tabs.open('notes');
            toast('Added to notes');
          })}
          highlight={color => applyToSelection(current => addHighlight(current, color))} />
      </main>
      <aside className="panel-right" aria-label="Reader tools">
        <ReaderToolNav items={studyTools} tabs={tabs} drawerOpen={drawerOpen} hasHighlights={highlights.length > 0}
          openDrawer={() => {
            setDrawerOpen(true);
            requestAnimationFrame(() => document.getElementById('ann-drawer')?.querySelector('button')?.focus());
          }} />
        <div className="rp-panels">
          <ReaderToolPanel active={tabs.active} id="learn"><ReaderToolGrid tools={studyTools} onOpen={tabs.open} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="summary"><ReaderSummary api={api} toast={toast} initial={reader.summary} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="quiz"><ReaderQuiz api={api} toast={toast} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="notes"><ReaderNotes api={api} toast={toast} draft={draft} setDraft={setDraft} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="chapters"><ReaderChapters api={api} toast={toast} jump={jumpToChapter} /></ReaderToolPanel>
        </div>
        <AnnotationsDrawer items={highlights} open={drawerOpen} close={closeDrawer} jump={jumpToHighlight}
          remove={id => saveHighlights(highlights.filter(item => item.id !== id))} />
      </aside>
    </div>
    <ReaderExplanation {...explanation} />
    <StudyExam api={api} topic={reader.topic} reader={reader.mode} open={examOpen} dismiss={() => setExamOpen(false)} />
    <div className={notice ? 'toast on' : 'toast'} id="toast" role="status">{notice?.text}</div>
  </>;
}

const root = document.getElementById('reader-root');
const payload = document.getElementById('reader-data')?.textContent;
if (root && payload) createRoot(root).render(<ReaderWorkspace reader={JSON.parse(payload)} />);
