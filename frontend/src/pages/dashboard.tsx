import 'vite/modulepreload-polyfill';
import '@fontsource-variable/dm-sans/index.css';
import '@fontsource/instrument-serif/latin-400.css';
import '@fontsource/instrument-serif/latin-400-italic.css';
import { ArrowRight, ArrowUp, ChevronDown, Clock3, Ellipsis, Home, LogOut, Moon, Sun, User, Trash2 } from 'lucide-react';
import { createRoot } from 'react-dom/client';
import { useEffect, useRef, useState } from 'react';
import { mutate } from '../api/client';
import { CreateSpace, createSpace, fileSource, sources, type Selection, type Source } from '../components/CreateSpace';
import { DeleteSpaceDialog, spaceTypes, type Space } from '../components/Spaces';
import '../styles/dashboard.css';

type Recent = Space & { excerpt: string; videoId: string };
type Data = {
  user: { name: string; email: string };
  spaces: Recent[];
  models: { id: string; label: string; available: boolean }[];
  model: string;
};

function Waves() {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const element = canvas.current!;
    const ctx = element.getContext('2d')!;
    const observer = new ResizeObserver(() => {
      const { clientWidth: w, clientHeight: h } = element;
      const scale = Math.min(devicePixelRatio, 2);
      element.width = w * scale;
      element.height = h * scale;
      ctx.scale(scale, scale);
      ctx.strokeStyle = '#527afa';
      ctx.lineWidth = 0.85;
      for (let i = 0; i < 72; i++) {
        const offset = i / 72;
        ctx.globalAlpha = 0.44 - offset * .31;
        ctx.beginPath();
        ctx.moveTo(0, h * (.26 + offset * .6));
        ctx.bezierCurveTo(.16*w, h*(-.04 + offset), .15*w, h*(1.12 - offset*.53), .46*w, h*.56);
        ctx.bezierCurveTo(.79*w, h*(.19 + offset), .82*w, h*(.08 + offset*.4), w, h*(.52 - offset*.34));
        ctx.stroke();
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return <canvas ref={canvas} aria-hidden="true" />;
}

function Dashboard({ user, spaces, models, model }: Data) {
  const [dark, setDark] = useState(() => (localStorage.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')) === 'dark');
  const [activeModel, setModel] = useState(model);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [selection, setSelection] = useState<Selection>();
  const [recent, setRecent] = useState(spaces);
  const [menu, setMenu] = useState('');
  const [deleting, setDeleting] = useState<Space>();
  const recentHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const close = () => setMenu('');
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') close(); };
    const restore = (event: PageTransitionEvent) => { if (event.persisted) location.reload(); };
    window.addEventListener('click', close);
    window.addEventListener('keydown', escape);
    window.addEventListener('pageshow', restore);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('keydown', escape);
      window.removeEventListener('pageshow', restore);
    };
  }, []);

  async function perform(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Try again.');
      setBusy(false);
    }
  }

  function startChat() {
    const question = message.trim();
    if (!question) return;
    perform(async () => {
      const topic = question.length > 60 ? question.slice(0, 60) + '…' : question;
      const id = await createSpace(topic, 'chat');
      location.assign('/chat/' + id + '?first=' + encodeURIComponent(question));
    });
  }

  function selectModel(id: string) {
    perform(async () => {
      const response = await mutate('/api/user/model', 'POST', { model_id: id });
      const result = await response.json();
      if (!response.ok || !result.ok) throw new Error(result.error || 'Model unavailable.');
      setModel(id);
      setBusy(false);
    });
  }

  return <div className="workspace" data-dark={dark} onDragOver={e => e.preventDefault()} onDrop={event => {
    event.preventDefault();
    const file = event.dataTransfer.files[0];
    if (file && !selection && !busy && !deleting) setSelection(fileSource(file));
  }}>
    <header className="bar">
      <a className="brand" href="/"><i aria-hidden="true" />Axiom</a>
      <nav><a href="/dashboard" aria-current="page"><Home />Dashboard</a><a href="/history"><Clock3 />History</a></nav>
      <div className="account">
        <button aria-label={dark ? 'Light theme' : 'Dark theme'} onClick={() => {
          localStorage.theme = dark ? 'light' : 'dark';
          setDark(!dark);
        }}>{dark ? <Sun /> : <Moon />}</button>
        <button className="avatar" aria-label="Account" aria-expanded={menu === 'user'} onClick={event => {
          event.stopPropagation();
          setMenu(menu === 'user' ? '' : 'user');
        }}>{[...user.name][0].toUpperCase()}</button>
        {menu === 'user' && <div className="popup">
          <strong>{user.name}</strong><small>{user.email}</small>
          <a href="/profile"><User /> Profile</a>
          <button disabled={busy} onClick={() => perform(async () => {
            if (!(await mutate('/api/auth/logout', 'POST')).ok) throw new Error('Sign out failed.');
            location.assign('/');
          })}><LogOut /> Sign out</button>
        </div>}
      </div>
    </header>
    <main>
      <section className="hero">
        <Waves />
        <h1>What are you <em>studying?</em></h1>
        <form className="composer" onSubmit={event => { event.preventDefault(); startChat(); }}>
          <textarea aria-label="Ask Axiom" placeholder="Ask Axiom anything…" rows={2} value={message}
            disabled={busy} onChange={e => setMessage(e.target.value)} onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                startChat();
              }
            }} />
          <footer>
            <label className="model">
              <span>{models.find(m => m.id === activeModel)?.label}</span><ChevronDown />
              <select aria-label="Tutor model" disabled={busy} value={activeModel} onChange={e => selectModel(e.target.value)}>
                {models.map(m => <option value={m.id} key={m.id} disabled={!m.available}>{m.label}{m.available ? '' : ' (unavailable)'}</option>)}
              </select>
            </label>
            <button aria-label="Start chat" className="primary send" disabled={!message.trim() || busy}><ArrowUp /></button>
          </footer>
        </form>
        {error && <p role="alert">{error}</p>}
        <div className="sources">
          {(Object.keys(sources) as Source[]).map(source => {
            const { Icon, label } = sources[source];
            return <button key={source} disabled={busy} className={source} onClick={() => setSelection({source})}>
              <Icon />{label}
            </button>;
          })}
        </div>
      </section>
      <section className="recent">
        <header><h2 tabIndex={-1} ref={recentHeading}>Recent spaces</h2><a href="/history">View all <ArrowRight /></a></header>
        {!recent.length && <p>Your study spaces will appear here.</p>}
        {recent.map(space => {
          const { Icon, label } = spaceTypes[space.type];
          const path = '/session/' + encodeURIComponent(space.id);
          return <article key={space.id} onContextMenu={event => { event.preventDefault(); setMenu(space.id); }}>
            <a href={path}>
              <span className={'kind ' + space.type}>
                <Icon />
                {/^[\w-]{11}$/.test(space.videoId) && <img loading="lazy" alt="" referrerPolicy="no-referrer"
                  src={'https://i.ytimg.com/vi/' + space.videoId + '/mqdefault.jpg'} onError={e => e.currentTarget.hidden = true} />}
              </span>
              <div><strong>{space.title}</strong><small>{label} · {space.excerpt || space.category || space.messageCount + (space.messageCount === 1 ? ' message' : ' messages')}</small></div>
              <time>{space.date}</time>
            </a>
            <button aria-label={'Actions for ' + space.title} aria-expanded={menu === space.id} onClick={event => {
              event.stopPropagation();
              setMenu(menu === space.id ? '' : space.id);
            }}><Ellipsis /></button>
            {menu === space.id && <div className="popup">
              <a href={path}><ArrowRight />Open space</a>
              <button onClick={() => setDeleting(space)}><Trash2 />Delete</button>
            </div>}
          </article>;
        })}
      </section>
    </main>
    {selection && <CreateSpace selection={selection} close={() => setSelection(undefined)} />}
    {deleting && <DeleteSpaceDialog space={deleting} onDismiss={() => setDeleting(undefined)} onDeleted={space => {
      setRecent(items => items.filter(item => item.id !== space.id));
      setDeleting(undefined);
      recentHeading.current?.focus();
    }} />}
  </div>;
}

const data: Data = JSON.parse(document.getElementById('dashboard-data')!.textContent!);
createRoot(document.getElementById('dashboard')!).render(<Dashboard {...data} />);
