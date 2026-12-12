import { FileText, Save, SquareCheck } from 'lucide-react';
import { useRef, useState } from 'react';
import { parseQuiz, type Question } from '../../api/questions';
import type { StudyAPI, TutorReply } from '../../api/study';
import { GenerateButton, StudyMarkdown, useStudyAction, type Toast } from './StudyControls';
import { studyPreview } from './preview';

export function StudySummary({ initial, youtube, api, toast }: {
  initial: string; youtube: boolean; api: StudyAPI; toast: Toast;
}) {
  const [summary, setSummary] = useState<TutorReply | undefined>(initial ? { result: '', result_html: initial } : undefined);
  const { busy, run } = useStudyAction(toast);
  return <>
    <div id="summary-content">
      {summary ? <div className="sum-card"><div className="sum-label">Summary</div>
        <StudyMarkdown className="sum-body" html={summary.result_html} text={summary.result} />
      </div> : <div className="panel-empty">
        <FileText size={32} style={{ color: 'var(--g5)' }} aria-hidden="true" />
        <h4>No summary yet</h4>
        <p>Generate a summary of this {youtube ? 'video' : 'topic'}.</p>
      </div>}
    </div>
    {!summary && <GenerateButton id="btn-summary" title="Generate Summary" busy={busy}
      onClick={() => void run(async () => {
        const result = await api.post<TutorReply>('summarize');
        setSummary(result);
        toast('Summary generated!');
      })} />}
  </>;
}

export function StudyQuestion({ question, number, reader = false }: { question: Question; number: number; reader?: boolean }) {
  const [answer, setAnswer] = useState<number>();
  return <div className="quiz-card">
    <div className="quiz-q">{!reader && 'Q'}{number + 1}. {question.question}</div>
    <div className="quiz-options">
      {question.options.map((option, index) => {
        const state = answer === undefined ? '' : question.correct === index ? ' correct' : answer === index ? ' wrong' : '';
        return <button type="button" className={'quiz-opt' + state} key={index}
          aria-pressed={answer === index} onClick={() => setAnswer(index)}>
          {String.fromCharCode(65 + index)}. {option}
        </button>;
      })}
      {!reader && <div className="quiz-exp">{question.explanation}</div>}
    </div>
  </div>;
}

export function StudyPractice({ api, toast }: { api: StudyAPI; toast: Toast }) {
  const [questions, setQuestions] = useState<Question[]>([]);
  const [fallback, setFallback] = useState('');
  const [count, setCount] = useState(5);
  const { busy, run } = useStudyAction(toast);
  async function generate() {
    const data = await api.post<{ result?: string; questions?: unknown }>('quiz', {
      num_questions: count, difficulty: 'intermediate',
    });
    const parsed = parseQuiz(data.questions ?? data.result);
    setQuestions(parsed);
    setFallback(parsed.length ? '' : (data.result || ''));
    toast('Quiz ready!');
  }

  return <>
    <div className="quiz-opts-row">
      {[5, 10, 15].map(value => <button type="button" className={value === count ? 'qpill active' : 'qpill'}
        aria-pressed={value === count} data-count={value} key={value} onClick={() => setCount(value)}>{value} Qs</button>)}
    </div>
    <div id="quiz-content">
      {questions.length ? questions.map((question, index) => <StudyQuestion question={question} key={index} number={index} />) :
        fallback ? <div className="quiz-card"><div className="quiz-plain">{fallback}</div></div> : <div className="panel-empty">
          <SquareCheck size={32} style={{ color: 'var(--g5)' }} aria-hidden="true" />
          <h4>No quiz yet</h4><p>Generate a quiz based on the content.</p>
        </div>}
    </div>
    {!questions.length && <GenerateButton id="btn-quiz" title="Generate Quiz" busy={busy} onClick={() => void run(generate)} />}
  </>;
}

const formats = [
  { title: 'Bold', label: <b>B</b>, wrap: (value: string) => '**' + value + '**' },
  { title: 'Italic', label: <i>I</i>, wrap: (value: string) => '_' + value + '_' },
  { title: 'Heading', label: 'H2', wrap: (value: string) => '\n## ' + value },
  { title: 'Bullet', label: '•', wrap: (value: string) => '\n- ' + value },
];

export function StudyNotes({ initial, api, toast }: { initial: string; api: StudyAPI; toast: Toast }) {
  const [draft, setDraft] = useState(initial);
  const { busy, run } = useStudyAction(toast);
  return <>
    <NotesEditor draft={draft} setDraft={setDraft} />
    <button type="button" className="gen-btn study-save-notes" disabled={busy} onClick={() => void run(async () => {
      await api.post('save_notes', { notes: draft });
      toast('Saved!');
    })}><Save size={13} aria-hidden="true" />Save Notes</button>
  </>;
}

export function NotesEditor({ draft, setDraft, reader = false, placeholder }: {
  draft: string; setDraft: (value: string) => void; reader?: boolean; placeholder?: string;
}) {
  const [preview, setPreview] = useState(false);
  const textarea = useRef<HTMLTextAreaElement>(null);

  function apply(wrap: (value: string) => string) {
    const input = textarea.current;
    if (!input) return;
    const { selectionStart, selectionEnd, value } = input;
    input.setRangeText(wrap(value.slice(selectionStart, selectionEnd)), selectionStart, selectionEnd, 'end');
    setDraft(input.value);
    input.focus();
  }

  return <div className="notes-editor">
    <div className="notes-tb">
      <div className="notes-mode-tabs">
        <button type="button" className={preview ? 'notes-mode' : 'notes-mode active'} aria-pressed={!preview}
          onClick={() => { setPreview(false); requestAnimationFrame(() => textarea.current?.focus()); }}>Write</button>
        <button type="button" className={preview ? 'notes-mode active' : 'notes-mode'} aria-pressed={preview}
          onClick={() => setPreview(true)}>Preview</button>
      </div>
      {!preview && <div className="notes-fmt-btns" id="notes-fmt-btns">
        {formats.map(format => <button type="button" className="ntb" key={format.title} title={format.title} aria-label={format.title}
          onMouseDown={event => event.preventDefault()}
          onClick={() => apply(reader ? value => format.wrap(value).replace(/^\n/, '') : format.wrap)}>{format.label}</button>)}
      </div>}
    </div>
    <textarea id="notes-ta" className="notes-ta" ref={textarea} value={draft} hidden={preview} aria-label="Study notes"
      placeholder={placeholder ?? (reader ? 'Type notes here, or highlight text → Add to notes…' :
        'Jot down your notes here… your thoughts, key takeaways, questions to revisit.')}
      onChange={event => setDraft(event.target.value)} />
    {preview && <StudyMarkdown id="notes-preview" className="notes-preview" html={studyPreview(draft)} text={draft} />}
  </div>;
}
