import 'vite/modulepreload-polyfill';
import {
  AlignLeft, ArrowLeft, BookOpen, ChevronRight, FileText, GraduationCap, Headphones,
  LayoutGrid, Lightbulb, NotebookPen, PenLine, Share2, SquareCheck, X,
} from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { studyApi, type TutorReply } from '../api/study';
import { AnnotationsDrawer, SelectionToolbar } from '../components/reader/ReaderAnnotations';
import { ListenButton, ReaderAudio } from '../components/reader/ReaderAudio';
import { ReaderChapters, ReaderNotes, ReaderQuiz, ReaderSummary } from '../components/reader/ReaderPanels';
import { loadHighlights, readSelection, snippetBounds, withHighlights, type Color, type Selection } from '../components/reader/highlights';
import { readerSource } from '../components/reader/source';
import { StudyMarkdown, useStudyAction } from '../components/study/StudyControls';
import { StudyExam } from '../components/study/StudyExam';
import '../styles/reader.css';
import '../styles/reader-audio.css';

type ReaderData = {
  sid: string; topic: string; mode: 'text' | 'audio'; audioUrl: string; source: string; summary: string; notes: string;
};

const tools = {
  summary: { name: 'Summary', description: 'Key points', Icon: FileText },
  quiz: { name: 'Quiz', description: 'Test yourself', Icon: SquareCheck },
  notes: { name: 'Notes', description: 'Your thoughts', Icon: NotebookPen },
  chapters: { name: 'Chapters', description: 'AI sections', Icon: BookOpen },
};
type Tool = keyof typeof tools;
type Tab = 'learn' | Tool;
const toolIds = Object.keys(tools) as Tool[];

function ToolPanel({ id, active, children }: { id: Tab; active: Tab; children: ReactNode }) {
  return <section className={active === id ? 'rp-panel active' : 'rp-panel'} id={'panel-' + id}
    role="tabpanel" aria-labelledby={'tab-' + id} hidden={active !== id}>{children}</section>;
}

function ReaderWorkspace({ reader }: { reader: ReaderData }) {
  const [api] = useState(() => studyApi(reader.sid));
  const [active, setActive] = useState<Tab>('learn');
  const [tabs, setTabs] = useState<Tool[]>([]);
  const [draft, setDraft] = useState(reader.notes);
  const [notice, setNotice] = useState<{ text: string }>();
  const [examOpen, setExamOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selection, setSelection] = useState<Selection>();
  const [explanationOpen, setExplanationOpen] = useState(false);
  const [explanation, setExplanation] = useState<TutorReply>();
  const highlightKey = 'ann_' + reader.sid;
  const [highlights, setHighlights] = useState(() => loadHighlights(highlightKey));
  const [wordCount, setWordCount] = useState(0);
  const source = useMemo(() => readerSource(reader.source), [reader.source]);
  const display = useMemo(() => withHighlights(source, highlights), [source, highlights]);
  const body = useRef<HTMLDivElement>(null);
  const nav = useRef<HTMLDivElement>(null);
  const slider = useRef<HTMLDivElement>(null);
  const drawerButton = useRef<HTMLButtonElement>(null);
  const firstHighlight = useRef(true);
  const markToPulse = useRef<HTMLElement | null>(null);
  const pulseTimer = useRef(0);
  const explain = useStudyAction(message => setExplanation({ result: message }));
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
  }, [active, tabs]);

  function switchTab(id: Tab) {
    setActive(id);
    setDrawerOpen(false);
  }

  function openTool(id: Tool) {
    setTabs(previous => previous.includes(id) ? previous : [...previous, id]);
    switchTab(id);
    requestAnimationFrame(() => document.getElementById('tab-' + id)?.focus());
  }

  function closeTab(id: Tool) {
    setTabs(previous => previous.filter(tab => tab !== id));
    if (id === active) switchTab('learn');
    requestAnimationFrame(() => document.getElementById('tab-' + (active === id ? 'learn' : active))?.focus());
  }

  function closeDrawer() {
    setDrawerOpen(false);
    drawerButton.current?.focus();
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

  function explainSelection(text: string) {
    setExplanation(undefined);
    setExplanationOpen(true);
    void explain.run(async () => setExplanation(await api.post<TutorReply>('text_explain', { text })));
  }

  function tabProps(id: Tab) {
    return {
      type: 'button' as const, role: 'tab', id: 'tab-' + id, 'aria-controls': 'panel-' + id,
      'aria-selected': active === id, tabIndex: active === id ? 0 : -1, onClick: () => switchTab(id),
    };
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
          explain={() => applyToSelection(({ text }) => { if (!explain.busy) explainSelection(text); })}
          chat={() => applyToSelection(() => toast('Chat from selection coming soon'))}
          addNote={() => applyToSelection(({ text }) => {
            setDraft(previous => (previous ? previous + '\n\n' : '') + '> ' + text);
            openTool('notes');
            toast('Added to notes');
          })}
          highlight={color => applyToSelection(current => addHighlight(current, color))} />
      </main>
      <aside className="panel-right" aria-label="Reader tools">
        <nav className="rp-nav">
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
            {tabs.map(id => {
              const { name, Icon } = tools[id];
              return <div className="rp-tab-dyn" key={id}>
                <button className={active === id ? 'rp-tab active' : 'rp-tab'} {...tabProps(id)}>
                  <Icon aria-hidden="true" style={{ color: 'var(--c-' + id + ')' }} />{name}
                </button>
                <button type="button" className="tab-close" title="Close" aria-label={'Close ' + name} onClick={() => closeTab(id)}>
                  <X aria-hidden="true" />
                </button>
              </div>;
            })}
          </div>
          <button ref={drawerButton} type="button" className="ann-nav-btn" aria-label="Annotations"
            aria-controls="ann-drawer" aria-expanded={drawerOpen} onClick={() => {
              setDrawerOpen(true);
              requestAnimationFrame(() => document.getElementById('ann-drawer')?.querySelector('button')?.focus());
            }}>
            <PenLine aria-hidden="true" />{highlights.length > 0 && <span id="ann-badge" />}
          </button>
        </nav>
        <div className="rp-panels">
          <ToolPanel active={active} id="learn">
            <div className="home-tools">
              <div className="tool-section-label">Generate</div>
              <div className="tool-grid">
                {toolIds.map(id => {
                  const { name, description, Icon } = tools[id];
                  return <button type="button" className={'tool-btn t-' + id} key={id} onClick={() => openTool(id)}>
                    <span className="tool-icon"><Icon aria-hidden="true" /></span>
                    <span className="tool-info"><span className="tool-name">{name}</span><span className="tool-desc">{description}</span></span>
                    <span className="tool-arrow"><ChevronRight aria-hidden="true" /></span>
                  </button>;
                })}
              </div>
            </div>
          </ToolPanel>
          <ToolPanel active={active} id="summary"><ReaderSummary api={api} toast={toast} initial={reader.summary} /></ToolPanel>
          <ToolPanel active={active} id="quiz"><ReaderQuiz api={api} toast={toast} /></ToolPanel>
          <ToolPanel active={active} id="notes"><ReaderNotes api={api} toast={toast} draft={draft} setDraft={setDraft} /></ToolPanel>
          <ToolPanel active={active} id="chapters"><ReaderChapters api={api} toast={toast} jump={jumpToChapter} /></ToolPanel>
        </div>
        <AnnotationsDrawer items={highlights} open={drawerOpen} close={closeDrawer} jump={jumpToHighlight}
          remove={id => saveHighlights(highlights.filter(item => item.id !== id))} />
      </aside>
    </div>
    <section className={'explain-overlay' + (explanationOpen ? ' open' : '')} inert={!explanationOpen} aria-hidden={!explanationOpen}
      aria-labelledby="explain-heading">
      <div className="explain-header">
        <span id="explain-heading"><Lightbulb aria-hidden="true" />Explanation</span>
        <button type="button" className="tb-btn" aria-label="Close explanation" onClick={() => setExplanationOpen(false)}><X aria-hidden="true" /></button>
      </div>
      <div className="explain-body" aria-live="polite">
        {explanation ? <StudyMarkdown id="explain-text" className="" html={explanation.result_html} text={explanation.result} /> : 'Explaining…'}
      </div>
    </section>
    <StudyExam api={api} topic={reader.topic} reader={reader.mode} open={examOpen} dismiss={() => setExamOpen(false)} />
    <div className={notice ? 'toast on' : 'toast'} id="toast" role="status">{notice?.text}</div>
  </>;
}

const root = document.getElementById('reader-root');
const payload = document.getElementById('reader-data')?.textContent;
if (root && payload) createRoot(root).render(<ReaderWorkspace reader={JSON.parse(payload)} />);
