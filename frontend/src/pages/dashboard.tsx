import 'vite/modulepreload-polyfill';
import '@fontsource-variable/manrope';
import '@fontsource/instrument-serif/latin-400.css';
import '@fontsource/instrument-serif/latin-400-italic.css';
import { ArrowRight, ArrowUp, ChevronDown, Clock3, Ellipsis, LayoutDashboard, LogOut, CalendarDays, Sparkles, LoaderCircle, Moon, Sun, User, Trash2 } from 'lucide-react';
import * as Menu from '@radix-ui/react-dropdown-menu';
import { AnimatePresence, MotionConfig, motion, useReducedMotion } from 'motion/react';
import { PressButton, Reveal, ViewSwitcher } from '../components/Controls';
import { createRoot } from 'react-dom/client';
import { useEffect, useRef, useState } from 'react';
import { mutate } from '../api/client';
import { CreateSpace, createSpace, fileSource, sources, type Selection, type Source } from '../components/CreateSpace';
import { YouTubeImport } from '../components/YouTubeImport';
import { DeleteSpaceDialog, spaceTypes, type Space } from '../components/Spaces';
import '../styles/dashboard.css';

type Recent = Space & { excerpt: string; videoId: string };
type Data = {
  user: { name: string; email: string };
  spaces: Recent[];
  models: { id: string; label: string; available: boolean }[];
  model: string;
};

const prompts = [
  'Explain how ocean tides work',
  'Quiz me on world history',
  'Help me plan a week of revision',
];

function Welcome({ name }: { name: string }) {
  const today = new Date();
  const hour = today.getHours();
  const period = hour < 12 ? 'morning' : hour < 18 ? 'afternoon' : 'evening';
  const first = name.trim().split(/\s+/)[0];
  return <div className={first.length > 6 ? "welcome long" : "welcome"}>
    <div className="date"><CalendarDays />{today.toLocaleDateString('en-US', {
      weekday: 'long', month: 'long', day: 'numeric',
    })}</div>
    <h1><Reveal>Good {period}{first.length <= 10 && <>, <em>{first}</em></>}.</Reveal></h1>
  </div>;
}

function Dashboard({ user, spaces, models, model }: Data) {
  const [dark, setDark] = useState(() => (localStorage.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')) === 'dark');
  const [activeModel, setModel] = useState(model);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [selection, setSelection] = useState<Selection>();
  const [youTubeUrl, setYouTubeUrl] = useState<string>();
  const [recent, setRecent] = useState(spaces);
  const [menu, setMenu] = useState('');
  const [deleting, setDeleting] = useState<Space>();
  const recentHeading = useRef<HTMLHeadingElement>(null);

  const [list, setList] = useState(() => localStorage.spaceLayout === 'list');
  const composer = useRef<HTMLTextAreaElement>(null);
  const reduced = useReducedMotion();
  useEffect(() => {
    const restore = (event: PageTransitionEvent) => { if (event.persisted) location.reload(); };
    window.addEventListener('pageshow', restore);
    return () => window.removeEventListener('pageshow', restore);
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
      <nav><a href="/dashboard" aria-current="page"><LayoutDashboard />Dashboard</a><a href="/history"><Clock3 />History</a></nav>
      <div className="account">
        <PressButton aria-label={dark ? 'Light theme' : 'Dark theme'} onClick={() => {
          localStorage.theme = dark ? 'light' : 'dark';
          setDark(!dark);
        }}>
          <AnimatePresence mode="wait" initial={false}>
            <motion.span key={String(dark)} initial={{ opacity: 0, rotate: -35 }} animate={{ opacity: 1, rotate: 0 }}
              exit={{ opacity: 0, rotate: 35 }} transition={{ duration: reduced ? 0 : .12 }}>
              {dark ? <Sun /> : <Moon />}
            </motion.span>
          </AnimatePresence>
        </PressButton>
        <Menu.Root>
          <Menu.Trigger className="avatar" aria-label="Account">{[...user.name][0].toUpperCase()}</Menu.Trigger>
          <Menu.Content className="popup" align="end" sideOffset={8}>
            <Menu.Label><strong>{user.name}</strong><small>{user.email}</small></Menu.Label>
            <Menu.Item asChild><a href="/profile"><User />Profile</a></Menu.Item>
            <Menu.Item disabled={busy} onSelect={() => perform(async () => {
              if (!(await mutate('/api/auth/logout', 'POST')).ok) throw new Error('Sign out failed.');
              location.assign('/');
            })}><LogOut />Sign out</Menu.Item>
          </Menu.Content>
        </Menu.Root>
      </div>
    </header>
    <main>
      <section className="hero">
        <Welcome name={user.name} />
        <form className="composer" onSubmit={event => { event.preventDefault(); startChat(); }}>
          <textarea ref={composer} aria-label="Ask Axiom" placeholder="What would you like to learn today?" rows={2} value={message}
            disabled={busy} onChange={e => setMessage(e.target.value)} onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                startChat();
              }
            }} />
          <footer>
            <label className="model">
              <Sparkles /><span>{models.find(m => m.id === activeModel)?.label}</span><ChevronDown />
              <select aria-label="Tutor model" disabled={busy} value={activeModel} onChange={e => selectModel(e.target.value)}>
                {models.map(m => <option value={m.id} key={m.id} disabled={!m.available}>{m.label}{m.available ? '' : ' (unavailable)'}</option>)}
              </select>
            </label>
            <PressButton type="submit" aria-label="Start chat" className="primary send" disabled={!message.trim() || busy}>{busy ? <LoaderCircle className="spin" /> : <ArrowUp />}</PressButton>
          </footer>
        </form>
        {error && <p role="alert">{error}</p>}
        <div className="sources">
          {(Object.keys(sources) as Source[]).map(source => {
            const { Icon, label } = sources[source];
            return <PressButton key={source} aria-label={label} disabled={busy || (source === 'youtube' && !!youTubeUrl)}
              className={source} onClick={() => setSelection({source})}>
              <Icon />{source === 'topic' ? <span><span className="verb">Study a </span>topic</span> : label}
            </PressButton>;
          })}
        </div>
      </section>
      <section className="recent">
        <header>
          <h2 tabIndex={-1} ref={recentHeading}>{recent.length ? 'Recent spaces' : 'Try a question'}</h2>
          {!!recent.length && <>
            <ViewSwitcher list={list} change={value => {
              localStorage.spaceLayout = value ? 'list' : 'grid';
              setList(value);
            }} />
            <a href="/history">View all <ArrowRight /></a>
          </>}
        </header>
        <div className={list && recent.length ? 'collection list' : 'collection'}>
          {!recent.length && prompts.map(prompt =>
            <PressButton className="prompt" key={prompt} disabled={busy} onClick={() => {
              setMessage(prompt);
              composer.current?.focus();
            }}>
              <span className="cover" /><strong>{prompt}</strong><ArrowUp />
            </PressButton>
          )}
          <AnimatePresence initial={false}>
            {recent.map(space => {
              const { Icon, label } = spaceTypes[space.type];
              const path = '/session/' + encodeURIComponent(space.id);
              return <motion.article key={space.id} layout={reduced ? false : 'position'}
                exit={{ opacity: 0, scale: .96 }} transition={{ duration: reduced ? 0 : .2 }}
                onContextMenu={event => { event.preventDefault(); setMenu(space.id); }}>
                <a href={path}>
                  <span className="cover">
                    {/^[\w-]{11}$/.test(space.videoId) && <img loading="lazy" alt="" referrerPolicy="no-referrer"
                      src={'https://i.ytimg.com/vi/' + space.videoId + '/mqdefault.jpg'} onError={e => e.currentTarget.hidden = true} />}
                  </span>
                  <div className="details">
                    <strong>{space.title}</strong>
                    <small><Icon />{label}<span>·</span><time>{space.date}</time></small>
                    {list && space.excerpt && <p>{space.excerpt}</p>}
                  </div>
                </a>
                <Menu.Root open={menu === space.id} onOpenChange={open => setMenu(open ? space.id : '')}>
                  <Menu.Trigger aria-label={'Actions for ' + space.title}><Ellipsis /></Menu.Trigger>
                  <Menu.Content className="popup" align="end" sideOffset={4} onCloseAutoFocus={e => {
                    if (deleting) e.preventDefault();
                  }}>
                    <Menu.Item asChild><a href={path}><ArrowRight />Open space</a></Menu.Item>
                    <Menu.Item onSelect={() => setDeleting(space)}><Trash2 />Delete</Menu.Item>
                  </Menu.Content>
                </Menu.Root>
              </motion.article>;
            })}
          </AnimatePresence>
        </div>
      </section>
    </main>
    {selection && <CreateSpace selection={selection} close={() => setSelection(undefined)} startYouTube={url => {
      setSelection(undefined);
      setYouTubeUrl(url);
    }} />}
    {youTubeUrl && <YouTubeImport url={youTubeUrl} dismiss={() => setYouTubeUrl(undefined)} />}
    {deleting && <DeleteSpaceDialog space={deleting} onDismiss={() => setDeleting(undefined)} onDeleted={space => {
      setRecent(items => items.filter(item => item.id !== space.id));
      setDeleting(undefined);
      recentHeading.current?.focus();
    }} />}
  </div>;
}

const data: Data = JSON.parse(document.getElementById('dashboard-data')!.textContent!);
createRoot(document.getElementById('dashboard')!).render(<MotionConfig reducedMotion="user"><Dashboard {...data} /></MotionConfig>);
