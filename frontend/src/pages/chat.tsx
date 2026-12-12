import 'vite/modulepreload-polyfill';
import { ArrowLeft, MessageCircle, Plus, Share2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { chatApi, type Thread } from '../api/chat';
import { ChatConversation, EmptyChat } from '../components/ChatConversation';

type ChatThread = Thread & { fresh?: boolean; visible?: boolean };

function ChatWorkspace({ sessionId, topic }: { sessionId: string; topic: string }) {
  const [api] = useState(() => chatApi(sessionId));
  const [threads, setThreads] = useState<ChatThread[]>([]);
  const [active, setActive] = useState<string>();
  const activeId = useRef<string>(undefined);
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set());
  const [initializing, setInitializing] = useState(true);
  const [changing, setChanging] = useState(false);
  const changingThreads = useRef(false);
  const [busy, setBusy] = useState<string>();
  const pendingId = useRef<string>(undefined);
  const [notice, setNotice] = useState<{ text: string }>();
  const firstQuestion = useRef(new URLSearchParams(location.search).get('first')?.trim() || '');

  function toast(text: string) {
    setNotice({ text });
  }

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(undefined), 3000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  function select(id?: string) {
    activeId.current = id;
    setActive(id);
    if (id) setOpened(current => current.has(id) ? current : new Set([...current, id]));
  }

  function addThread(thread: Thread, visible: boolean) {
    setThreads(previous => [...previous, { ...thread, fresh: true, visible }]);
    select(thread.id);
  }

  useEffect(() => {
    const controller = new AbortController();
    async function restore() {
      try {
        const { threads } = await api.list(controller.signal);
        if (controller.signal.aborted) return;
        if (threads.length) {
          setThreads(threads);
          select(threads[threads.length - 1].id);
        } else {
          const thread = await api.create();
          if (!controller.signal.aborted) addThread(thread, false);
        }
      } catch {
        if (!controller.signal.aborted) toast('Could not load chats');
      } finally {
        if (!controller.signal.aborted) setInitializing(false);
      }
    }
    void restore();
    return () => controller.abort();
  }, [api]);

  function begin(id: string) {
    if (pendingId.current || changingThreads.current || activeId.current !== id) return false;
    pendingId.current = id;
    setBusy(id);
    return true;
  }

  function finish() {
    pendingId.current = undefined;
    setBusy(undefined);
  }

  async function changeThreads(action: () => Promise<void>) {
    if (initializing || changingThreads.current) return;
    changingThreads.current = true;
    setChanging(true);
    try {
      await action();
    } finally {
      changingThreads.current = false;
      setChanging(false);
    }
  }

  async function newThread() {
    await changeThreads(async () => {
      try {
        const thread = await api.create();
        addThread(thread, true);
      } catch {
        toast('Could not create chat');
      }
    });
  }

  async function deleteThread(id: string) {
    if (pendingId.current === id) return;
    await changeThreads(async () => {
      try {
        await api.remove(id);
      } catch {
        toast('Delete failed');
        return;
      }
      setThreads(previous => previous.filter(thread => thread.id !== id));
      setOpened(previous => new Set([...previous].filter(openId => openId !== id)));
      if (activeId.current === id) {
        select(undefined);
        try {
          addThread(await api.create(), false);
        } catch {
          toast('Could not create chat');
          return;
        }
      }
      toast('Chat deleted');
    });
  }

  function takeFirstQuestion() {
    const text = firstQuestion.current;
    if (!text) return '';
    firstQuestion.current = '';
    const url = new URL(location.href);
    url.searchParams.delete('first');
    window.history.replaceState(window.history.state, '', url);
    return text;
  }

  function saveThread(id: string, name?: string) {
    setThreads(previous => previous.map(thread =>
      thread.id === id ? { ...thread, name: name || thread.name, visible: true } : thread));
  }

  return <>
    <div className="layout" aria-busy={initializing}>
      <header className="topbar">
        <a href="/dashboard" className="tb-btn" aria-label="Back to Dashboard"><ArrowLeft aria-hidden="true" /></a>
        <a href="/" className="tb-logo">Axiom</a>
        <div className="tb-sep" />
        <span className="tb-name" title={topic}>{topic || 'Chat Session'}</span>
        <span className="tb-badge"><MessageCircle aria-hidden="true" />Chat</span>
        <div className="tb-gap" />
        <button type="button" className="tb-btn" aria-label="Share" onClick={() => toast('Share coming soon')}><Share2 aria-hidden="true" /></button>
      </header>
      <div className="tab-bar-wrap">
        <nav className="tab-bar" aria-label="Chat threads">
          {threads.filter(thread => thread.visible !== false).map(thread => (
            <div className={thread.id === active ? 'thread-tab active' : 'thread-tab'} key={thread.id}>
              <button className="tab-select" type="button" aria-current={thread.id === active ? 'true' : undefined}
                onClick={() => select(thread.id)}>
                {thread.id === active && <span className="tab-dot" aria-hidden="true" />}
                <span className="tab-name" title={thread.name}>{thread.name}</span>
              </button>
              <button type="button" className="tab-close" aria-label={'Close ' + thread.name}
                title={busy === thread.id ? 'Wait for the reply before closing this chat' : 'Close'}
                disabled={changing || busy === thread.id} onClick={() => void deleteThread(thread.id)}>✕</button>
            </div>
          ))}
          <button type="button" className="tab-new-btn" aria-label="New chat" title="New chat"
            disabled={initializing || changing} onClick={() => void newThread()}><Plus aria-hidden="true" /></button>
        </nav>
      </div>
      {threads.filter(thread => opened.has(thread.id)).map(thread => (
        <ChatConversation key={thread.id} api={api} thread={thread} topic={topic} fresh={!!thread.fresh}
          active={thread.id === active} busy={!!busy || changing} sending={busy === thread.id}
          start={begin} finish={finish} saved={name => saveThread(thread.id, name)} takeFirstQuestion={takeFirstQuestion} toast={toast} />
      ))}
      {!active && <main className="chat-area">
        <div className="chat-messages"><EmptyChat disabled send={() => undefined} /></div>
      </main>}
    </div>
    <div className={notice ? 'toast on' : 'toast'} role="status">{notice?.text}</div>
  </>;
}

const root = document.getElementById('chat-root');
if (root?.dataset.sessionId) {
  createRoot(root).render(<ChatWorkspace sessionId={root.dataset.sessionId} topic={root.dataset.topic || ''} />);
}
