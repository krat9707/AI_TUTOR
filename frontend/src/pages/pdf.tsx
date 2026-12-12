import 'vite/modulepreload-polyfill';
import { ArrowLeft, FileText, GraduationCap, Image, MessageCircle, Share2 } from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import { pdfApi } from '../api/pdf';
import { studyApi } from '../api/study';
import { selectedPdfPassage, usePdfAnnotations, type PdfSelection } from '../components/pdf/annotations';
import { PdfChatComposer, PdfChatHistory, usePdfChat } from '../components/pdf/PdfChat';
import { PdfFigures, usePdfFigures } from '../components/pdf/PdfFigures';
import { PdfOcr } from '../components/pdf/PdfOcr';
import { PdfViewer, pdfScrollBehavior } from '../components/pdf/PdfViewer';
import { AnnotationsDrawer, ReaderExplanation, SelectionToolbar, useReaderExplanation } from '../components/reader/ReaderAnnotations';
import { ListenButton } from '../components/reader/ReaderAudio';
import { snippetBounds } from '../components/reader/highlights';
import { ReaderChapters, ReaderNotes, ReaderQuiz, ReaderSummary } from '../components/reader/ReaderPanels';
import { ReaderToolGrid, ReaderToolNav, ReaderToolPanel, studyTools, useReaderTabs, type StudyTool } from '../components/reader/ReaderTools';
import { StudyExam } from '../components/study/StudyExam';
import '../styles/reader.css';
import '../styles/pdf.css';

type PdfData = { sid: string; topic: string; url: string; source: string; summary: string; notes: string };
type Tool = StudyTool | 'figures' | 'chat';
type Mode = 'pdf' | 'ocr';

function PdfWorkspace({ pdf }: { pdf: PdfData }) {
  const [api] = useState(() => studyApi(pdf.sid));
  const [documentApi] = useState(() => pdfApi(pdf.sid));
  const [mode, setMode] = useState<Mode>(pdf.url ? 'pdf' : 'ocr');
  const [ocrOpened, setOcrOpened] = useState(!pdf.url);
  const [draft, setDraft] = useState(pdf.notes);
  const [examOpen, setExamOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selection, setSelection] = useState<PdfSelection>();
  const [pdfJump, setPdfJump] = useState<{ page: number }>();
  const [ocrJump, setOcrJump] = useState<{ id: number } | { snippet: string }>();
  const [notice, setNotice] = useState<{ text: string }>();
  const firstHighlight = useRef(true);
  const source = useRef<HTMLElement>(null);
  const ocr = useRef<HTMLDivElement>(null);
  const tabs = useReaderTabs<Tool>(() => setDrawerOpen(false));
  const annotations = usePdfAnnotations(documentApi, pdf.sid);
  const explanation = useReaderExplanation(api);
  const figures = usePdfFigures(documentApi);
  const chat = usePdfChat(pdf.sid, toast);
  const { show: showTab } = tabs;
  const tools = {
    ...studyTools,
    figures: { name: 'Figures', Icon: Image, description: figures.length ? 'Extracted images' : undefined },
    chat: { name: 'Chat', Icon: MessageCircle },
  };

  function toast(text: string) { setNotice({ text }); }

  useEffect(() => {
    if (chat.restored) showTab('chat');
  }, [chat.restored, showTab]);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(undefined), 3000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  useEffect(() => {
    const element = source.current;
    if (!element) return;
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const selected = selectedPdfPassage(element, mode);
        if (selected || !document.activeElement?.closest('#sel-toolbar')) setSelection(selected);
      });
    };
    const reposition = () => setSelection(previous => previous ? selectedPdfPassage(element, mode) : undefined);
    document.addEventListener('selectionchange', update);
    document.addEventListener('mouseup', update);
    element.addEventListener('scroll', reposition, true);
    window.addEventListener('resize', reposition);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener('selectionchange', update);
      document.removeEventListener('mouseup', update);
      element.removeEventListener('scroll', reposition, true);
      window.removeEventListener('resize', reposition);
    };
  }, [mode]);

  useLayoutEffect(() => {
    const element = ocr.current;
    if (!element || mode !== 'ocr' || !ocrJump) return;
    const mark = 'id' in ocrJump && element.querySelector('mark[data-ann-id="' + ocrJump.id + '"]');
    const bounds = 'snippet' in ocrJump ? snippetBounds(element, ocrJump.snippet) : mark && mark.getBoundingClientRect();
    if (bounds) element.scrollTo({
      top: element.scrollTop + bounds.top - element.getBoundingClientRect().top - element.clientHeight / 3,
      behavior: pdfScrollBehavior(),
    });
  }, [mode, ocrJump]);

  function clearSelection() {
    const selection = window.getSelection();
    if (selection && source.current?.contains(selection.anchorNode)) selection.removeAllRanges();
    setSelection(undefined);
  }

  function changeMode(next: Mode) {
    clearSelection();
    setPdfJump(undefined);
    setOcrJump(undefined);
    if (next === 'ocr') setOcrOpened(true);
    setMode(next);
  }

  function applyToSelection(action: (selected: PdfSelection) => void) {
    if (!selection) return;
    clearSelection();
    action(selection);
  }

  function openDrawer() {
    setDrawerOpen(true);
    requestAnimationFrame(() => document.getElementById('ann-drawer')?.querySelector('button')?.focus());
  }

  function closeDrawer() {
    setDrawerOpen(false);
    document.getElementById('ann-nav-btn')?.focus();
  }

  function jumpToHighlight(id: number) {
    const item = annotations.items.find(annotation => annotation.id === id);
    if (!item) return;
    if (item.page > 0) {
      changeMode('pdf');
      setPdfJump({ page: item.page });
    } else {
      changeMode('ocr');
      setOcrJump({ id });
    }
  }

  const ocrWordCount = useMemo(() => pdf.source.match(/\S+/g)?.length || 0, [pdf.source]);
  return <>
    <div className="layout">
      <header className="topbar">
        <a href="/dashboard" className="tb-btn" title="Back" aria-label="Back to Dashboard"><ArrowLeft aria-hidden="true" /></a>
        <a href="/" className="tb-logo">Axiom</a>
        <div className="tb-sep" />
        <span className="tb-name" title={pdf.topic}>{pdf.topic}</span>
        <span className="tb-badge"><FileText aria-hidden="true" />PDF</span>
        <div className="tb-gap" />
        <button type="button" className="exam-topbar-btn" onClick={() => setExamOpen(true)}>
          <GraduationCap aria-hidden="true" />New Exam
        </button>
        <ListenButton reader={ocr} toast={toast} prepare={() => flushSync(() => changeMode('ocr'))} />
        <div className="tb-sep" />
        <button type="button" className="tb-btn" title="Share" aria-label="Share" onClick={() => toast('Share coming soon')}>
          <Share2 aria-hidden="true" />
        </button>
      </header>
      <main ref={source} className="panel-left" onKeyDown={event => {
        if (event.key === 'Escape') clearSelection();
      }}>
        <PdfViewer topic={pdf.topic} url={pdf.url} mode={mode} changeMode={changeMode}
          ocrWordCount={ocrWordCount} annotations={annotations.items} jump={pdfJump}>
          {ocrOpened && <PdfOcr source={pdf.source} visible={mode === 'ocr'} annotations={annotations.items} region={ocr} />}
        </PdfViewer>
        <SelectionToolbar selection={selection} close={clearSelection}
          explain={() => applyToSelection(({ text }) => explanation.explain(text))}
          chat={() => applyToSelection(({ text }) => {
            chat.setDraft('Explain this: "' + text.slice(0, 200) + '"');
            tabs.open('chat', false);
            chat.input.current?.focus();
          })}
          addNote={() => applyToSelection(({ text }) => {
            setDraft(previous => (previous ? previous + '\n\n' : '') + '> ' + text);
            tabs.open('notes');
            toast('Added to notes');
          })}
          highlight={color => applyToSelection(selected => {
            if (!annotations.ready) { toast('Highlights are still loading.'); return; }
            if (mode === 'pdf' && !selected.rects.length) { toast('Select text in the PDF view to highlight'); return; }
            annotations.add(selected, color);
            if (firstHighlight.current) {
              firstHighlight.current = false;
              openDrawer();
            }
          })} />
      </main>
      <aside className="panel-right" aria-label="PDF study tools">
        <ReaderToolNav items={tools} tabs={tabs} drawerOpen={drawerOpen}
          hasHighlights={annotations.items.length > 0} openDrawer={openDrawer} />
        <div className="rp-panels">
          <ReaderToolPanel active={tabs.active} id="learn"><ReaderToolGrid tools={tools} onOpen={tabs.open} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="summary"><ReaderSummary api={api} toast={toast} initial={pdf.summary} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="quiz"><ReaderQuiz api={api} toast={toast} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="notes"><ReaderNotes api={api} toast={toast} draft={draft} setDraft={setDraft}
            placeholder="Type notes here, or select text in the PDF and click Add to Notes…" /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="chapters"><ReaderChapters api={api} toast={toast} jump={snippet => {
            if (!snippet) return;
            changeMode('ocr');
            setOcrJump({ snippet });
          }} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="figures"><PdfFigures figures={figures} /></ReaderToolPanel>
          <ReaderToolPanel active={tabs.active} id="chat">
            <PdfChatHistory active={tabs.active === 'chat'} messages={chat.messages} busy={chat.busy} error={chat.error} />
          </ReaderToolPanel>
        </div>
        <PdfChatComposer input={chat.input} draft={chat.draft} setDraft={chat.setDraft} busy={chat.loading || chat.busy}
          send={() => chat.send(() => tabs.open('chat', false))} />
        <AnnotationsDrawer pdf items={annotations.items} open={drawerOpen} close={closeDrawer}
          jump={jumpToHighlight} remove={annotations.remove} retry={annotations.failed ? annotations.retry : undefined} />
      </aside>
    </div>
    <ReaderExplanation {...explanation} />
    <StudyExam api={api} topic={pdf.topic} reader="pdf" open={examOpen} dismiss={() => setExamOpen(false)} />
    <div className={notice ? 'toast on' : 'toast'} id="toast" role="status">{notice?.text}</div>
  </>;
}

const root = document.getElementById('pdf-root');
const payload = document.getElementById('pdf-data')?.textContent;
if (root && payload) createRoot(root).render(<PdfWorkspace pdf={JSON.parse(payload)} />);
