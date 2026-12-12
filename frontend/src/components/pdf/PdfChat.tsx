import { MessageCircle, Send } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { chatApi, type Message, type SavedMessage } from '../../api/chat';
import { Dots, StudyMarkdown, useStudyAction, type Toast } from '../study/StudyControls';

export function usePdfChat(sid: string, toast: Toast) {
  const [api] = useState(() => chatApi(sid));
  const [thread] = useState({ id: 'pdf_chat_' + sid, name: 'PDF Chat' });
  const [messages, setMessages] = useState<SavedMessage[]>([]);
  const [draft, setDraft] = useState('');
  const [restored, setRestored] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const input = useRef<HTMLTextAreaElement>(null);
  const { busy, run } = useStudyAction(setError);

  useEffect(() => {
    const controller = new AbortController();
    void api.messages(thread.id, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      setMessages(data.messages);
      setRestored(data.messages.length > 0);
    }).catch(() => {
      if (!controller.signal.aborted) toast('Could not load the saved PDF chat.');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api, thread.id]);

  function send(open: () => void) {
    const message = draft.trim();
    if (!message || loading || busy) return;
    void run(async () => {
      const history: Message[] = [...messages, { role: 'user', content: message }];
      open();
      setError('');
      setDraft('');
      setMessages(history);
      try {
        const reply = await api.send(thread, message, history.slice(-8).map(({ role, content }) => ({ role, content })));
        setMessages([...messages, { role: 'user', content: message },
          { role: 'assistant', content: reply.result, content_html: reply.result_html }]);
      } catch (error) {
        setMessages(messages);
        setDraft(current => current || message);
        throw error;
      } finally {
        input.current?.focus();
      }
    });
  }
  return { messages, draft, restored, loading, error, busy, input, setDraft, send };
}

export function PdfChatHistory({ messages, busy, active, error }: {
  messages: SavedMessage[]; busy: boolean; active: boolean; error: string;
}) {
  const content = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!active) return;
    const panel = content.current?.parentElement;
    if (panel) panel.scrollTop = panel.scrollHeight;
  }, [active, messages, busy, error]);

  return <div className="chat-messages" id="chat-messages" ref={content} aria-live="polite">
    {messages.length === 0 && !error && <div className="chat-empty"><MessageCircle aria-hidden="true" />
      <div>Ask anything about this document</div>
    </div>}
    {messages.map((message, index) => <StudyMarkdown key={index}
      className={'chat-bubble ' + (message.role === 'user' ? 'user' : 'ai')}
      html={message.role === 'assistant' ? message.content_html : undefined} text={message.content} />)}
    {busy && <div className="chat-thinking" role="status" aria-label="Preparing a reply"><Dots /></div>}
    {error && <p className="chat-bubble ai" role="alert">{error}</p>}
  </div>;
}

export function PdfChatComposer({ input, draft, setDraft, busy, send }: {
  input: RefObject<HTMLTextAreaElement | null>; draft: string; setDraft: (value: string) => void;
  busy: boolean; send: () => void;
}) {
  useLayoutEffect(() => {
    const element = input.current;
    if (!element) return;
    element.style.height = 'auto';
    element.style.height = Math.min(element.scrollHeight, 120) + 'px';
  }, [draft, input]);

  return <form className="rp-chat-bar" id="rp-chat-bar" onSubmit={event => { event.preventDefault(); send(); }}>
    <textarea className="rp-chat-input" id="rp-chat-input" aria-label="Ask about this document"
      placeholder="Ask about this document…" rows={1} ref={input} value={draft} onChange={event => setDraft(event.target.value)}
      onKeyDown={event => {
        if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
        event.preventDefault();
        send();
      }} />
    <button type="submit" className="rp-chat-send" id="rp-chat-send" aria-label="Send message" disabled={busy}><Send aria-hidden="true" /></button>
  </form>;
}
