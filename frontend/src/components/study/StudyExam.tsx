import { ArrowLeft, ArrowRight, Check, Clock, X } from 'lucide-react';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { parseQuiz, type Question } from '../../api/questions';
import type { StudyAPI } from '../../api/study';
import { StudyDialog, useStudyAction } from './StudyControls';

type ExamSettings = { num_questions: number; time_limit: number; difficulty: string };
type ReaderMode = 'text' | 'audio' | 'pdf';

export function StudyExam({ topic, api, open, dismiss, reader }: {
  topic: string; api: StudyAPI; open: boolean; dismiss: () => void; reader?: ReaderMode;
}) {
  const [settings, setSettings] = useState<ExamSettings>({
    num_questions: 20, time_limit: 30, difficulty: 'mixed',
  });
  const [exam, setExam] = useState<{ questions: Question[]; deadline: number }>();
  const [error, setError] = useState('');
  const { busy, run } = useStudyAction(setError);

  function launch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void run(async () => {
      setError('');
      const data = await api.post<{ questions?: unknown; result?: string }>('exam', settings);
      const questions = parseQuiz(data.questions ?? data.result);
      if (!questions.length) throw new Error('Could not parse exam questions. Try again.');
      setExam({ questions, deadline: Date.now() + settings.time_limit * 60_000 });
      dismiss();
    });
  }

  return <>
    {open && <StudyDialog id="exam-modal" title="New Exam" busy={busy} onClose={() => { setError(''); dismiss(); }}>
      <p className="sub">{reader === 'pdf' ? "Timed test generated from this PDF's content." : reader ?
        <>Timed test generated from {reader === 'audio' ? 'the audio lecture transcript' : 'your pasted text'}.</> :
        <>Set up your exam for <strong>{topic || 'this topic'}</strong>.</>}</p>
      <form onSubmit={launch}>
        {error && <p className="study-dialog-error" role="alert">{error}</p>}
        <div className="mf">
          <div className="mf-row">
            <div><label htmlFor="exam-nq">Questions</label>
              <select className="msel" id="exam-nq" value={settings.num_questions}
                onChange={event => setSettings({ ...settings, num_questions: Number(event.target.value) })}>
                {[10, 15, 20, 30].map(value => <option key={value} value={value}>{value}{!reader && ' questions'}</option>)}
              </select>
            </div>
            <div><label htmlFor="exam-time">Time limit</label>
              <select className="msel" id="exam-time" value={settings.time_limit}
                onChange={event => setSettings({ ...settings, time_limit: Number(event.target.value) })}>
                {[15, 30, 45, 60].map(value => <option key={value} value={value}>{value} {reader ? 'min' : 'minutes'}</option>)}
              </select>
            </div>
          </div>
          <div><label htmlFor="exam-diff">Difficulty</label>
            <select className="msel" id="exam-diff" value={settings.difficulty}
              onChange={event => setSettings({ ...settings, difficulty: event.target.value })}>
              {['Easy', 'Intermediate', 'Mixed', 'Hard'].map(value => <option key={value} value={value.toLowerCase()}>{value}</option>)}
            </select>
          </div>
        </div>
        <div className="mactions">
          <button type="button" className="mbtn mbtn-cancel" disabled={busy} onClick={() => { setError(''); dismiss(); }}>Cancel</button>
          <button id="exam-start-btn" type="submit" className="mbtn mbtn-go" disabled={busy}>{busy ? 'Generating…' : 'Start Exam'}</button>
        </div>
      </form>
    </StudyDialog>}
    {exam && <ExamSession {...exam} topic={topic} reader={reader} close={() => setExam(undefined)} />}
  </>;
}

function ExamSession({ topic, questions, deadline, close, reader }: {
  topic: string; questions: Question[]; deadline: number; close: () => void; reader?: ReaderMode;
}) {
  const [index, setIndex] = useState(0);
  const [answers, setAnswers] = useState<Record<number, number>>({});
  const [seconds, setSeconds] = useState(() => Math.max(0, Math.ceil((deadline - Date.now()) / 1000)));
  const [finished, setFinished] = useState(false);
  const done = finished || seconds === 0;
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    if (done) return;
    const tick = () => setSeconds(Math.max(0, Math.ceil((deadline - Date.now()) / 1000)));
    const interval = window.setInterval(tick, 1000);
    return () => window.clearInterval(interval);
  }, [deadline, done]);

  const question = questions[index];
  const correct = questions.filter((item, number) => answers[number] === item.correct).length;
  const score = Math.round(correct / questions.length * 100);
  const last = index + 1 === questions.length;
  const rating = score >= 80 ? (reader ? 'Excellent!' : 'Excellent work!') :
    score >= 60 ? 'Good effort!' : 'Keep studying!';
  const resultIcon = score >= 80 ? '🎉' : score >= 60 ? '👍' : '📚';

  return <dialog id="exam-screen" ref={dialog} aria-labelledby="exam-title" onCancel={event => event.preventDefault()}>
    <div className="exam-topbar">
      <span className="exam-title" id="exam-title">{reader ? 'Exam' : 'Exam — ' + (topic || 'Session')}</span>
      <div className={seconds <= 60 ? 'exam-timer warning' : 'exam-timer'} id="exam-timer">
        <Clock size={16} aria-hidden="true" />
        <span id="exam-timer-display">{Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')}</span>
      </div>
      <button type="button" className="tb-btn" aria-label={reader && !done ? 'Finish exam' : 'Close exam'}
        onClick={reader && !done ? () => setFinished(true) : close}><X aria-hidden="true" /></button>
    </div>
    <div className="exam-progress-bar"><div className="exam-progress-fill" id="exam-progress-fill"
      style={{ width: (done ? 100 : index / questions.length * 100) + '%' }} /></div>
    <div className="exam-body">
      {done ? <div className="results-wrap">
        <div className="results-score">{score}%</div>
        <div className="results-label">{correct} / {questions.length} correct</div>
        <div className="results-detail">{reader !== 'audio' && resultIcon + ' '}{rating}</div>
        <button type="button" className="exam-nav-btn study-close-result" onClick={close}>{reader ? 'Close' : 'Close Exam'}</button>
      </div> : <>
        <div className="exam-q-num" id="exam-q-num">Question {index + 1} of {questions.length}</div>
        <div className="exam-question" id="exam-question">{question.question}</div>
        <div className="exam-opts" id="exam-opts">
          {question.options.map((option, optionIndex) => <button type="button" key={optionIndex}
            className={'exam-opt' + (answers[index] === optionIndex ? ' selected' : '')}
            aria-pressed={answers[index] === optionIndex}
            onClick={() => setAnswers(previous => ({ ...previous, [index]: optionIndex }))}>
            {String.fromCharCode(65 + optionIndex)}. {option}
          </button>)}
        </div>
      </>}
    </div>
    {!done && <div className="exam-nav">
      <button type="button" className="exam-nav-btn secondary" disabled={index === 0}
        onClick={() => setIndex(previous => Math.max(0, previous - 1))}><ArrowLeft aria-hidden="true" />{reader ? 'Prev' : 'Previous'}</button>
      {last ? <button type="button" className="exam-nav-btn" id="exam-finish-btn" onClick={() => setFinished(true)}>
        {reader ? 'Finish' : <>Finish Exam <Check aria-hidden="true" /></>}
      </button> :
        <button type="button" className="exam-nav-btn" id="exam-next-btn"
          onClick={() => setIndex(previous => Math.min(previous + 1, questions.length - 1))}>Next <ArrowRight aria-hidden="true" /></button>}
    </div>}
  </dialog>;
}
