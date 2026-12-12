import { ArrowUp, Paperclip, Sparkles, SquareCheck } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react';
import { ChatRequestError, type ChatAPI, type Message, type SavedMessage, type Thread } from '../api/chat';
import { parseQuiz, type Question } from '../api/questions';
import { ChatQuiz } from './ChatQuiz';

type Entry =
  | { kind: 'user'; text: string; saved?: boolean }
  | { kind: 'system'; text: string }
  | { kind: 'assistant'; text: string; html?: string; saved?: boolean }
  | { kind: 'saved-quiz' }
  | { kind: 'quiz'; questions: Question[] };

const starters = [
  'Explain recursion simply',
  'Quiz me on photosynthesis',
  'How does the stock market work?',
  'Summarise the French Revolution',
];

function restoreEntry(message: SavedMessage): Entry {
  if (message.role === 'user') return { kind: 'user', text: message.content, saved: true };
  if (message.kind === 'quiz') return { kind: 'saved-quiz' };
  return { kind: 'assistant', text: message.content, html: message.content_html, saved: true };
}

export function EmptyChat({ send, disabled }: { send: (text: string) => void; disabled: boolean }) {
  return <div className="empty-state">
    <div className="empty-icon"><Sparkles aria-hidden="true" /></div>
    <div className="empty-title">What do you want to learn?</div>
    <div className="empty-sub">Ask anything — I'll explain, quiz you, and help it stick.</div>
    <div className="starter-chips">
      {starters.map(text => <button className="chip" type="button" onClick={() => send(text)} key={text} disabled={disabled}>{text}</button>)}
    </div>
  </div>;
}

type Props = {
  api: ChatAPI;
  thread: Thread;
  topic: string;
  active: boolean;
  fresh: boolean;
  busy: boolean;
  sending: boolean;
  start: (id: string) => boolean;
  finish: () => void;
  saved: (name?: string) => void;
  takeFirstQuestion: () => string;
  toast: (text: string) => void;
};

export function ChatConversation({
  api, thread, topic, active, fresh, busy, sending, start, finish, saved, takeFirstQuestion, toast,
}: Props) {
  const [draft, setDraft] = useState('');
  const [entries, setEntries] = useState<Entry[]>([]);
  const [loading, setLoading] = useState(!fresh);
  const [loadFailed, setLoadFailed] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const messages = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const history = useRef<Message[]>([]);
  const id = thread.id;

  useEffect(() => {
    if (fresh) return;
    const controller = new AbortController();
    api.messages(id, controller.signal).then(data => {
      history.current = data.messages.map(({ role, content }) => ({ role, content }));
      setEntries(data.messages.map(restoreEntry));
    }).catch(() => {
      if (!controller.signal.aborted) setLoadFailed(true);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api, fresh, id, loadAttempt]);

  function scroll() {
    if (!messages.current || messages.current.closest('main')?.hidden) return;
    const element = messages.current;
    element.scrollTo({
      top: element.scrollHeight,
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
    });
  }

  useLayoutEffect(scroll, [entries, sending, active]);
  useLayoutEffect(() => {
    if (!input.current || !active) return;
    input.current.style.height = 'auto';
    input.current.style.height = Math.min(input.current.scrollHeight, 160) + 'px';
  }, [draft, active]);

  function add(entry: Entry) {
    setEntries(previous => [...previous, entry]);
  }

  function appendAssistant(text: string, html?: string) {
    add({ kind: 'assistant', text, html });
    history.current.push({ role: 'assistant', content: text });
  }

  async function reply(message: string, fromQuiz = false) {
    if (!start(id)) return;
    if (!fromQuiz) {
      setDraft('');
      history.current.push({ role: 'user', content: message });
      add({ kind: 'user', text: message });
    }
    try {
      const result = await api.send(thread, message, history.current);
      appendAssistant(result.result, result.result_html);
      saved(result.thread_name);
    } catch (error) {
      add({ kind: 'system', text: error instanceof ChatRequestError ? 'Error: ' + error.message : 'Network error.' });
    } finally {
      finish();
      if (!fromQuiz && !input.current?.closest('main')?.hidden) input.current?.focus();
    }
  }

  async function quiz(hint?: string) {
    if (loading || loadFailed || !start(id)) return;
    if (hint) setDraft('');
    const text = hint || 'Quiz me';
    add({ kind: 'user', text });
    history.current.push({ role: 'user', content: text });
    try {
      const result = await api.quiz(thread, hint || topic || 'the topic');
      saved();
      const questions = parseQuiz(result.result);
      if (questions.length) {
        add({ kind: 'quiz', questions });
        history.current.push({ role: 'assistant', content: '[Quiz generated]' });
      } else {
        appendAssistant(result.result, result.result_html);
      }
    } catch (error) {
      add({ kind: 'system', text: error instanceof ChatRequestError ? 'Quiz failed: ' + error.message : 'Network error.' });
    } finally {
      finish();
    }
  }

  function send(raw: string) {
    const text = raw.trim();
    if (!text || loading || loadFailed || busy) return;
    if (/^(quiz me|take a quiz|test me|generate quiz)/i.test(text)) void quiz(text);
    else void reply(text);
  }

  useEffect(() => {
    if (!active || busy || loading || loadFailed) return;
    const text = takeFirstQuestion();
    if (text) send(text);
  });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    send(draft);
  }

  return <main className="chat-area" hidden={!active}>
    <div className="chat-messages" ref={messages} aria-live="polite">
      {!entries.length && !loading && !loadFailed && <EmptyChat send={send} disabled={busy} />}
      {loading && <div className="msg-row system"><div className="bubble-system" role="status">Loading chat…</div></div>}
      {loadFailed && <div className="msg-row system">
        <div className="bubble-system" role="alert">Could not load chat. <button className="chip" type="button" onClick={() => {
          setLoadFailed(false);
          setLoading(true);
          setLoadAttempt(attempt => attempt + 1);
        }}>Retry</button></div>
      </div>}
      {entries.map((entry, index) => {
        switch (entry.kind) {
          case 'user':
            return <div className={entry.saved ? 'msg-row user' : 'msg-row user incoming'} key={index}>
              <div className="bubble-user">{entry.text}</div>
            </div>;
          case 'system':
            return <div className="msg-row system" key={index}><div className="bubble-system">{entry.text}</div></div>;
          case 'assistant':
            return <div className={entry.saved ? 'msg-row ai' : 'msg-row ai incoming'} key={index}>
              {/* The server renders Markdown with raw HTML disabled. */}
              {entry.html !== undefined
                ? <div className="bubble-ai" dangerouslySetInnerHTML={{ __html: entry.html }} />
                : <div className="bubble-ai"><p>{entry.text}</p></div>}
            </div>;
          case 'saved-quiz':
            return <div className="msg-row ai" key={index}>
              <div className="bubble-ai completed-quiz">Quiz completed — start a new one to practice again.</div>
            </div>;
          case 'quiz':
            return <div className="msg-row ai incoming" key={index}><ChatQuiz questions={entry.questions} busy={busy} onProgress={scroll}
              explain={question => {
                const correct = question.options[question.correct] || '';
                return reply('Explain why "' + correct + '" is correct for: "' + question.question + '"', true);
              }}
              onResults={(correct, total, percent) => history.current.push({
                role: 'assistant', content: 'Quiz: ' + correct + '/' + total + ' (' + percent + '%)',
              })} /></div>;
        }
      })}
      {sending && <div className="msg-row ai"><div className="thinking" role="status" aria-label="Thinking">
        <div className="dot" /><div className="dot" /><div className="dot" />
      </div></div>}
    </div>
    <form className="input-bar" onSubmit={submit}>
      <div className="input-wrap">
        <textarea className="chat-input" ref={input} placeholder="Learn anything…" aria-label="Learn anything" rows={1}
          value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={event => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              send(draft);
            }
          }} />
        <div className="input-right">
          <button type="button" className="ia-btn" title="Quick quiz" aria-label="Quick quiz"
            disabled={busy || loading || loadFailed} onClick={() => void quiz()}><SquareCheck aria-hidden="true" /></button>
          <button type="button" className="ia-btn" title="Attach (coming soon)" aria-label="Attach (coming soon)"
            onClick={() => toast('Attachments coming soon')}><Paperclip aria-hidden="true" /></button>
          <button type="submit" className="send-btn" aria-label="Send message" disabled={busy || loading || loadFailed}>
            <ArrowUp aria-hidden="true" />
          </button>
        </div>
      </div>
    </form>
  </main>;
}
