import { useState } from 'react';

export type Question = {
  question: string;
  options: string[];
  correct: number;
  explanation: string;
};

function correctIndex(answer: unknown, options: string[]) {
  const text = String(answer ?? '').trim();
  if (!text) return -1;
  const letter = text.match(/^([a-d])(?:[.)]|$)/i);
  if (letter) return letter[1].toUpperCase().charCodeAt(0) - 65;
  if (/^[0-3]$/.test(text)) return Number(text);
  const match = text.toLowerCase();
  const exact = options.findIndex(option => option.toLowerCase() === match);
  return exact >= 0 ? exact : options.findIndex(option => {
    const candidate = option.toLowerCase();
    return candidate.includes(match) || match.includes(candidate);
  });
}

export function parseQuiz(text: string): Question[] {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    const array = text.match(/\[[\s\S]*\]/);
    if (!array) return [];
    try {
      value = JSON.parse(array[0]);
    } catch {
      return [];
    }
  }
  if (!Array.isArray(value)) return [];
  return value.flatMap(item => {
    if (typeof item?.question !== 'string' || !Array.isArray(item.options) ||
      !item.options.length || !item.options.every((option: unknown) => typeof option === 'string')) return [];
    return [{
      question: item.question,
      options: item.options,
      correct: correctIndex(item.answer ?? item.correct_answer, item.options),
      explanation: typeof item.explanation === 'string' ? item.explanation : '',
    }];
  });
}

export function ChatQuiz({ questions, busy, explain, onResults, onProgress }: {
  questions: Question[];
  busy: boolean;
  explain: (question: Question) => Promise<void>;
  onResults: (correct: number, count: number, percent: number) => void;
  onProgress: () => void;
}) {
  const [index, setIndex] = useState(0);
  const [answers, setAnswers] = useState<number[]>([]);
  const [advance, setAdvance] = useState(false);
  const [showResults, setShowResults] = useState(false);
  const question = questions[index];
  const answer = answers[index];
  const last = index + 1 === questions.length;
  const correct = answers.filter((value, number) => value === questions[number].correct).length;
  const percent = Math.round(correct / questions.length * 100);

  async function explainAnswer() {
    setAdvance(true);
    await explain(question);
    onProgress();
  }

  function next() {
    if (last) {
      setShowResults(true);
      onResults(correct, questions.length, percent);
    } else {
      setIndex(index + 1);
      setAdvance(false);
    }
    onProgress();
  }

  function retry() {
    setIndex(0);
    setAnswers([]);
    setAdvance(false);
    setShowResults(false);
    onProgress();
  }

  return <div className="quiz-card">
    <div className="quiz-card-header">
      <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="var(--c-ai)" strokeWidth="2.5">
        <polyline points="9 11 12 14 22 4" /><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
      </svg>
      <span className="quiz-card-label">Quiz · Question {index + 1} of {questions.length}</span>
    </div>
    <div className="quiz-card-body" key={index}>
      {showResults ? <div className="quiz-results">
        <div className="quiz-score">{percent}%</div>
        <div className="quiz-score-label">
          {correct}/{questions.length} correct — {percent >= 80 ? 'Excellent! 🎉' : percent >= 60 ? 'Good effort! 👍' : 'Keep studying 📚'}
        </div>
        <button type="button" className="quiz-retry-btn" onClick={retry}>↺ Retry</button>
      </div> : <>
        <div className="quiz-q-text">{question.question}</div>
        <div className="quiz-opts">
          {question.options.map((option, number) => {
            const feedback = answer === undefined ? '' : number === question.correct ? ' correct' : number === answer ? ' wrong' : '';
            return <button type="button" key={number} disabled={answer !== undefined}
              className={'quiz-opt' + (answer === undefined ? '' : ' answered') + feedback}
              onClick={() => { setAnswers([...answers, number]); onProgress(); }}>
              <span className="quiz-opt-letter" aria-hidden="true">{String.fromCharCode(65 + number)}</span>{option}
            </button>;
          })}
        </div>
        {answer !== undefined && <>
          <div className={'quiz-feedback ' + (answer === question.correct ? 'fb-correct' : 'fb-wrong')} role="status">
            {answer === question.correct ? '✓ Correct!' : '✗ Incorrect.'} {question.explanation}
          </div>
          {!advance && <div className="quiz-explain-row">
            <span className="quiz-explain-lbl">Want an explanation?</span>
            <button type="button" className="qxbtn yes" disabled={busy} onClick={explainAnswer}>Yes, explain</button>
            <button type="button" className="qxbtn" onClick={() => { setAdvance(true); onProgress(); }}>Skip</button>
          </div>}
        </>}
        <div className="quiz-nav">
          <span className="quiz-counter">{index + 1} / {questions.length}</span>
          {advance && <button type="button" className="quiz-next-btn" disabled={busy} onClick={next}>
            {last ? 'See Results →' : 'Next →'}
          </button>}
        </div>
      </>}
    </div>
  </div>;
}
