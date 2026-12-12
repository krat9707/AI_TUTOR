import { Send } from 'lucide-react';
import { useLayoutEffect, useRef, useState } from 'react';
import type { StudyAPI, TutorReply } from '../../api/study';
import { Dots, StudyMarkdown, useStudyAction } from './StudyControls';
import { studyPreview } from './preview';

export type StudyMessage = { author: 'ai' | 'user'; text?: string; html?: string };

const hints = {
  youtube: ['Summarise the video', 'What are the key points?', 'Explain the main concept'],
  topic: ['Where should I start?', 'Explain the basics', 'Give me a quick overview'],
};

export function StudyChat({ topic, youtube, api, saved, active }: {
  topic: string; youtube: boolean; api: StudyAPI; saved: StudyMessage[]; active: boolean;
}) {
  const [messages, setMessages] = useState(saved);
  const [draft, setDraft] = useState('');
  const input = useRef<HTMLTextAreaElement>(null);
  const list = useRef<HTMLDivElement>(null);
  function append(message: StudyMessage) {
    setMessages(current => [...current, message]);
  }
  const { busy, run } = useStudyAction(text => append({ author: 'ai', text }));

  useLayoutEffect(() => {
    const textarea = input.current;
    if (!active || !textarea) return;
    textarea.style.height = 'auto';
    textarea.style.height = Math.min(textarea.scrollHeight, 110) + 'px';
  }, [active, draft]);

  useLayoutEffect(() => {
    const element = list.current;
    if (element && active && (busy || messages.length > saved.length)) element.scrollTop = element.scrollHeight;
  }, [busy, active, messages, saved.length]);

  async function send(raw: string) {
    const question = raw.trim();
    if (!question) return;
    await run(async () => {
      setDraft('');
      append({ author: 'user', text: question, html: studyPreview(question) });
      const reply = await api.post<TutorReply>('tutor', { question, context: '' });
      append({ author: 'ai', text: reply.result, html: reply.result_html });
    });
  }

  return <>
    <div className="chat-msgs" id="chat-msgs" ref={list} aria-live="polite">
      <div className="msg ai">
        <div className="msg-av">AI</div>
        <div className="msg-bub">👋 Hi! I'm your AI tutor for <strong>{topic || 'this topic'}</strong>. {youtube
          ? "I've read the full transcript — ask me anything about the video."
          : "Ask me anything and I'll help you learn."}</div>
      </div>
      {messages.map((message, index) => <div className={'msg ' + message.author} key={index}>
        <div className="msg-av">{message.author === 'ai' ? 'AI' : 'Me'}</div>
        <StudyMarkdown className="msg-bub" html={message.html} text={message.text} />
      </div>)}
      {busy && <div className="msg ai"><div className="msg-av">AI</div><div className="typing-ind" role="status" aria-label="Thinking"><Dots /></div></div>}
    </div>
    <form className="chat-input-wrap" onSubmit={event => { event.preventDefault(); void send(draft); }}>
      <div className="chat-input-row">
        <textarea id="chat-ta" className="chat-ta" ref={input} value={draft} rows={1}
          placeholder={'Ask anything about ' + (topic || 'this topic') + '…'} aria-label="Ask the tutor"
          onChange={event => setDraft(event.target.value)} onKeyDown={event => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              void send(draft);
            }
          }} />
        <button type="submit" id="chat-send" className="chat-send" title="Send" aria-label="Send" disabled={busy}><Send aria-hidden="true" /></button>
      </div>
      <div className="chat-hints">
        {hints[youtube ? 'youtube' : 'topic'].map(text => <button key={text} type="button" className="chat-hint"
          onClick={() => void send(text)}>{text}</button>)}
      </div>
    </form>
  </>;
}
