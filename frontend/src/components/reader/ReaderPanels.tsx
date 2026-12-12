import { Save } from 'lucide-react';
import { useState } from 'react';
import { parseQuiz, type Question } from '../../api/questions';
import type { StudyAPI, TutorReply } from '../../api/study';
import { GenerateButton, StudyMarkdown, useStudyAction, type Toast } from '../study/StudyControls';
import { NotesEditor, StudyQuestion } from '../study/StudyPanels';

type ToolProps = { api: StudyAPI; toast: Toast };
type Chapter = { title: string; summary: string; start_snippet?: string };

export function ReaderSummary({ api, toast, initial }: ToolProps & { initial: string }) {
  const [response, setResponse] = useState<TutorReply>();
  const { busy, run } = useStudyAction(toast);
  return <div className="tp-body">
    {!response && <GenerateButton id="summary-gen-btn" title={initial ? 'Regenerate Summary' : 'Generate Summary'}
      busy={busy} onClick={() => void run(async () => setResponse(await api.post<TutorReply>('summarize')))} />}
    <div id="summary-output">
      {response ? <StudyMarkdown className="output-card" html={response.result_html} text={response.result} /> :
        initial && <StudyMarkdown className="output-card" html={initial} />}
    </div>
  </div>;
}

const difficulties = [['easy', 'Easy'], ['intermediate', 'Medium'], ['hard', 'Hard']] as const;

export function ReaderQuiz({ api, toast }: ToolProps) {
  const [difficulty, setDifficulty] = useState<string>('easy');
  const [count, setCount] = useState(5);
  const [questions, setQuestions] = useState<Question[]>([]);
  const { busy, run } = useStudyAction(toast);

  async function generate() {
    setQuestions([]);
    const result = await api.post<{ questions?: unknown; result?: string }>('quiz', { difficulty, num_questions: count });
    const items = parseQuiz(result.questions ?? result.result);
    if (!items.length) throw new Error('Could not parse quiz.');
    setQuestions(items);
  }

  return <div className="tp-body">
    <div className="pill-row" role="group" aria-label="Quiz difficulty">
      {difficulties.map(([value, label]) => <button type="button" key={value} aria-pressed={difficulty === value}
        className={difficulty === value ? 'qpill active' : 'qpill'} onClick={() => setDifficulty(value)}>{label}</button>)}
    </div>
    <div className="pill-row" role="group" aria-label="Quiz length">
      {[5, 10, 15].map(value => <button type="button" key={value} aria-pressed={count === value}
        className={count === value ? 'qpill active' : 'qpill'} onClick={() => setCount(value)}>{value} Qs</button>)}
    </div>
    <GenerateButton id="quiz-gen-btn" title="Generate Quiz" busy={busy} onClick={() => void run(generate)} />
    <div id="quiz-output">
      {questions.map((question, index) => <StudyQuestion key={index} number={index} question={question} reader />)}
    </div>
  </div>;
}

export function ReaderNotes({ api, toast, draft, setDraft, placeholder }: ToolProps & {
  draft: string; setDraft: (value: string) => void; placeholder?: string;
}) {
  const { busy, run } = useStudyAction(toast);
  return <div className="tp-body">
    <NotesEditor draft={draft} setDraft={setDraft} reader placeholder={placeholder} />
    <button type="button" className="save-btn" disabled={busy} onClick={() => void run(async () => {
      await api.post('save_notes', { notes: draft });
      toast('Notes saved');
    })}><Save aria-hidden="true" />Save Notes</button>
  </div>;
}

export function ReaderChapters({ api, toast, jump }: ToolProps & { jump: (snippet: string) => void }) {
  const [chapters, setChapters] = useState<Chapter[]>([]);
  const { busy, run } = useStudyAction(toast);
  return <div className="tp-body">
    {!chapters.length && <GenerateButton id="chapters-gen-btn" title="Split into Chapters"
      busy={busy} onClick={() => void run(async () => {
        const result = await api.post<{ chapters: unknown }>('text_chapters');
        const items = Array.isArray(result.chapters) ? result.chapters.filter((chapter): chapter is Chapter =>
          chapter && typeof chapter.title === 'string' && typeof chapter.summary === 'string' &&
          (chapter.start_snippet == null || typeof chapter.start_snippet === 'string')) : [];
        if (!items.length) throw new Error('Could not generate chapters.');
        setChapters(items);
      })} />}
    <div id="chapters-output">
      {chapters.map((chapter, index) => <button type="button" className="chapter-card" key={index}
        onClick={() => jump(chapter.start_snippet || '')}>
        <span className="chapter-num">Chapter {index + 1}</span>
        <span className="chapter-title">{chapter.title}</span>
        <span className="chapter-summary">{chapter.summary}</span>
      </button>)}
    </div>
  </div>;
}
