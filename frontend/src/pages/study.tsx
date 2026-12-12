import 'vite/modulepreload-polyfill';
import { ArrowLeft, BookOpen, ClipboardCheck, FileText, Lightbulb, MessageCircle, Pencil, PlayCircle, Settings, Share2, SquareCheck } from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { studyApi } from '../api/study';
import { StudyChat, type StudyMessage } from '../components/study/StudyChat';
import { StudyExam } from '../components/study/StudyExam';
import { StudyNotes, StudyPractice, StudySummary } from '../components/study/StudyPanels';
import { StudyConcept, StudyVideo } from '../components/study/StudyVideo';
import '../styles/study.css';

type StudyData = {
  sid: string; topic: string; category: string; level: string; goal: string;
  youtube: boolean; videoId: string; videoTitle: string;
  summary: string; notes: string; messages: StudyMessage[];
};
type Explanation = { explanation: string; explanation_html?: string };

const tools = [
  { id: 'chat', name: 'Chat', Icon: MessageCircle },
  { id: 'summary', name: 'Summary', Icon: FileText },
  { id: 'quiz', name: 'Quiz', Icon: SquareCheck },
  { id: 'notes', name: 'Notes', Icon: Pencil },
];

function Topic({ study }: { study: StudyData }) {
  return <div className="topic-pane">
    <div className="orbit" aria-hidden="true">
      {[160, 240, 340].map(size => <div className="orbit-ring" key={size}
        style={{ width: size, height: size, marginLeft: -size / 2, marginTop: -size / 2 }} />)}
    </div>
    <div className="topic-icon" aria-hidden="true">📚</div>
    <div className="topic-name">{study.topic || 'Untitled Space'}</div>
    <div className="topic-meta">
      {study.category || 'General'}{study.level && ' · ' + study.level}
      {study.goal && <><br />{study.goal}</>}
    </div>
  </div>;
}

function ToolPanel({ id, selected, children }: { id: string; selected: boolean; children: ReactNode }) {
  return <div className={'tab-panel' + (selected ? ' active' : '')} id={'panel-' + id}
    role="tabpanel" aria-labelledby={'tab-' + id} hidden={!selected}>{children}</div>;
}

function StudyWorkspace({ study }: { study: StudyData }) {
  const [api] = useState(() => studyApi(study.sid));
  const [active, setActive] = useState('chat');
  const [concepts, setConcepts] = useState<{ id: string; name: string }[]>([]);
  const [examOpen, setExamOpen] = useState(false);
  const [notice, setNotice] = useState<{ text: string }>();
  const nextConcept = useRef(0);
  const nav = useRef<HTMLElement>(null);
  const slider = useRef<HTMLDivElement>(null);
  const explanations = useRef(new Map<string, Promise<Explanation>>());

  function toast(text: string) { setNotice({ text }); }

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(undefined), 3000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  useLayoutEffect(() => {
    const tab = nav.current?.querySelector<HTMLButtonElement>('[aria-selected="true"]');
    const bar = slider.current;
    if (!nav.current || !tab || !bar) return;
    const wrapper = tab.closest<HTMLElement>('.study-concept-tab') || tab;
    function position() {
      if (!bar) return;
      bar.style.left = wrapper.offsetLeft + 'px';
      bar.style.width = wrapper.offsetWidth + 'px';
    }
    position();
    const observer = new ResizeObserver(position);
    observer.observe(nav.current);
    observer.observe(wrapper);
    return () => observer.disconnect();
  }, [active, concepts]);

  function openConcept(name: string) {
    const existing = concepts.find(item => item.name === name);
    const id = existing?.id || 'concept-' + ++nextConcept.current;
    if (!existing) setConcepts(previous => [...previous, { id, name }]);
    setActive(id);
    requestAnimationFrame(() => document.getElementById('tab-' + id)?.scrollIntoView({ block: 'nearest', inline: 'nearest' }));
  }

  function closeConcept(id: string) {
    setConcepts(previous => previous.filter(item => item.id !== id));
    if (active === id) {
      setActive('chat');
      document.getElementById('tab-chat')?.focus();
    }
  }

  const loadExplanation = useCallback((name: string) => {
    const cached = explanations.current.get(name);
    if (cached) return cached;
    const request = api.post<Explanation>('explain_concept', { concept: name }).then(result => {
      if (!result.explanation) throw new Error('Please try again.');
      return result;
    });
    explanations.current.set(name, request);
    void request.catch(() => {
      if (explanations.current.get(name) === request) explanations.current.delete(name);
    });
    return request;
  }, [api]);

  function tabProps(id: string) {
    return {
      id: 'tab-' + id, type: 'button' as const, role: 'tab', 'data-tab': id,
      'aria-controls': 'panel-' + id, 'aria-selected': active === id,
      tabIndex: active === id ? 0 : -1, onClick: () => setActive(id),
    };
  }

  return <>
    <div className="layout">
      <header className="topbar">
        <a href="/dashboard" className="tb-btn" title="Back" aria-label="Back to Dashboard"><ArrowLeft aria-hidden="true" /></a>
        <a href="/dashboard" className="tb-logo">Axiom</a>
        <div className="tb-sep" />
        <span className="tb-name" title={study.topic}>{study.topic || 'Untitled Space'}</span>
        {study.youtube ? <span className="tb-badge youtube"><PlayCircle aria-hidden="true" />YouTube</span> :
          <span className="tb-badge topic"><BookOpen aria-hidden="true" />Topic</span>}
        <div className="tb-gap" />
        <button type="button" className="exam-btn" title="Take a full exam" onClick={() => setExamOpen(true)}>
          <ClipboardCheck aria-hidden="true" />New Exam
        </button>
        <button type="button" className="tb-btn" title="Share" aria-label="Share" onClick={async () => {
          try { await navigator.clipboard.writeText(location.href); toast('Link copied!'); }
          catch { toast('Could not copy the link.'); }
        }}><Share2 aria-hidden="true" /></button>
        <button type="button" className="tb-btn" title="Settings" aria-label="Settings" onClick={() => toast('Settings coming soon')}>
          <Settings aria-hidden="true" />
        </button>
      </header>
      <main className="panel-left">
        {study.youtube ? <StudyVideo id={study.videoId} title={study.videoTitle || study.topic} api={api} toast={toast}
          onConcept={openConcept} clearExplanations={() => explanations.current.clear()} /> : <Topic study={study} />}
      </main>
      <aside className="panel-right">
        <nav className="tabs" role="tablist" aria-label="Study tools" ref={nav} onKeyDown={event => {
          if (!(event.target instanceof HTMLButtonElement) || event.target.getAttribute('role') !== 'tab') return;
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
          const tabs = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
          const index = tabs.indexOf(event.target);
          const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 :
            (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
          event.preventDefault();
          tabs[next].focus();
          tabs[next].click();
        }}>
          <div id="tab-slider" ref={slider} aria-hidden="true" />
          {tools.map(({ id, name, Icon }) => <button key={id} className={'tab' + (active === id ? ' active' : '')} {...tabProps(id)}>
            <Icon aria-hidden="true" />{name}
          </button>)}
          {concepts.map(({ id, name }) => <div className="study-concept-tab" key={id}>
            <button className={'tab concept-tab' + (active === id ? ' active' : '')} {...tabProps(id)}>
              <Lightbulb aria-hidden="true" /><span className="concept-tab-name" title={name}>{name}</span>
            </button>
            <button type="button" className="concept-tab-close" title="Close" aria-label={'Close ' + name} onClick={() => closeConcept(id)}>×</button>
          </div>)}
        </nav>
        <div className="tab-panels">
          <ToolPanel id="chat" selected={active === 'chat'}>
            <StudyChat topic={study.topic} youtube={study.youtube} api={api} saved={study.messages} active={active === 'chat'} />
          </ToolPanel>
          <ToolPanel id="summary" selected={active === 'summary'}>
            <StudySummary initial={study.summary} youtube={study.youtube} api={api} toast={toast} />
          </ToolPanel>
          <ToolPanel id="quiz" selected={active === 'quiz'}>
            <StudyPractice api={api} toast={toast} />
          </ToolPanel>
          <ToolPanel id="notes" selected={active === 'notes'}>
            <StudyNotes initial={study.notes} api={api} toast={toast} />
          </ToolPanel>
          {concepts.map(({ id, name }) => <ToolPanel id={id} selected={active === id} key={id}>
            <StudyConcept name={name} load={loadExplanation} />
          </ToolPanel>)}
        </div>
      </aside>
    </div>
    <StudyExam topic={study.topic} api={api} open={examOpen} dismiss={() => setExamOpen(false)} />
    <div className={notice ? 'toast on' : 'toast'} id="toast" role="status">{notice?.text}</div>
  </>;
}

const root = document.getElementById('study-root');
const payload = document.getElementById('study-data')?.textContent;
if (root && payload) createRoot(root).render(<StudyWorkspace study={JSON.parse(payload)} />);
