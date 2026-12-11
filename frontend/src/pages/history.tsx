import 'vite/modulepreload-polyfill';
import {
  AlignLeft, ArrowRight, BookOpen, FileText, Headphones, Inbox, LayoutGrid,
  MessageCircle, PlayCircle, Plus, Search, Tag, Trash2,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { mutate } from '../api/client';
import { StudyNavigation, StudyTopbar, type Learner } from '../components/StudyNavigation';
import '../styles/history.css';

const spaceTypes = {
  youtube: { label: 'YouTube', Icon: PlayCircle },
  pdf: { label: 'PDF', Icon: FileText },
  topic: { label: 'Topic', Icon: BookOpen },
  audio: { label: 'Audio', Icon: Headphones },
  text: { label: 'Text', Icon: AlignLeft },
  chat: { label: 'Chat', Icon: MessageCircle },
};
const filters = ['all', 'youtube', 'pdf', 'topic', 'audio'] as const;
type Filter = typeof filters[number];
type Space = {
  id: string;
  type: keyof typeof spaceTypes;
  title: string;
  category: string;
  level: string;
  date: string;
  messageCount: number;
};
type HistoryData = { user: Learner; spaces: Space[] };

function SpaceCard({ space, onDelete }: { space: Space; onDelete: () => void }) {
  const { label, Icon } = spaceTypes[space.type];
  return (
    <div className="space-row">
      <a className={`s-card type-${space.type}`} href={`/session/${encodeURIComponent(space.id)}`}>
        <div className="s-stripe" />
        <div className="s-body">
          <div className="s-icon"><Icon size={16} aria-hidden="true" /></div>
          <div className="s-info">
            <div className="s-topic">{space.title}</div>
            <div className="s-meta">
              {space.category && <span className="s-meta-item"><Tag size={10} aria-hidden="true" />{space.category}</span>}
              {space.level && <span className="s-meta-item">{space.level}</span>}
              <span className="s-meta-item">
                <MessageCircle size={10} aria-hidden="true" />
                {space.messageCount} {space.messageCount === 1 ? 'message' : 'messages'}
              </span>
            </div>
          </div>
        </div>
        <div className="s-right">
          <span className="s-badge">{label}</span>
          <span className="s-date">{space.date}</span>
          <span className="s-arrow"><ArrowRight size={11} aria-hidden="true" /></span>
        </div>
      </a>
      <button type="button" className="space-delete" aria-label={`Delete ${space.title}`} onClick={onDelete}>
        <Trash2 size={16} aria-hidden="true" />
      </button>
    </div>
  );
}

function DeleteSpaceDialog({
  space, onDismiss, onDeleted,
}: { space: Space; onDismiss: () => void; onDeleted: (space: Space) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  async function confirm() {
    setPending(true);
    setError('');
    try {
      const response = await mutate(`/api/session/${encodeURIComponent(space.id)}/delete`, 'DELETE');
      if (!response.ok) throw new Error('Could not delete this space. Try again.');
      dialog.current?.close();
      onDeleted(space);
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Could not delete this space. Try again.');
      setPending(false);
    }
  }

  return (
    <dialog
      className="delete-dialog"
      ref={dialog}
      aria-labelledby="delete-title"
      aria-describedby="delete-description"
      onClose={onDismiss}
      onCancel={event => { if (pending) event.preventDefault(); }}
    >
      <h2 id="delete-title">Delete this space?</h2>
      <p id="delete-description">“{space.title}” and its saved work will be permanently deleted.</p>
      {error && <p role="alert" className="history-error">{error}</p>}
      {pending && <p role="status">Deleting space…</p>}
      <div className="dialog-actions">
        <button type="button" autoFocus disabled={pending} onClick={() => dialog.current?.close()}>Cancel</button>
        <button type="button" className="delete-confirm" disabled={pending} onClick={confirm}>Delete space</button>
      </div>
    </dialog>
  );
}

function StudyHistory({ user, spaces: initialSpaces }: HistoryData) {
  const [spaces, setSpaces] = useState(initialSpaces);
  const [filter, setFilter] = useState<Filter>('all');
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<Space | null>(null);
  const [status, setStatus] = useState('');
  const heading = useRef<HTMLHeadingElement>(null);

  const query = search.trim().toLowerCase();
  const visible = spaces.filter(space =>
    (filter === 'all' || space.type === filter) && space.title.toLowerCase().includes(query),
  );
  const stats = [
    { id: 'total', label: 'Total spaces', count: spaces.length },
    { id: 'yt', label: 'YouTube videos', count: spaces.filter(space => space.type === 'youtube').length },
    { id: 'other', label: 'PDFs, topics & audio', count: spaces.filter(space =>
      ['pdf', 'topic', 'audio'].includes(space.type)).length },
  ];

  function remove(space: Space) {
    setSpaces(current => current.filter(item => item.id !== space.id));
    setStatus(`Deleted “${space.title}”.`);
    setSelected(null);
    heading.current?.focus();
  }

  return (
    <>
      <a className="skip-content" href="#history-heading">Skip to history</a>
      <StudyNavigation learner={user} current="/history" />
      <main className="main">
        <StudyTopbar title="History" />
        <div className="page">
          <div className="page-header">
            <h1 className="page-h1" id="history-heading" tabIndex={-1} ref={heading}>Study History</h1>
          </div>
          <dl className="stats-row" aria-label="Study totals">
            {stats.map(({ id, label, count }) => (
              <div key={id} className="stat-card">
                <dt className="stat-lbl">{label}</dt>
                <dd className="stat-num" id={`stat-${id}`}>{count}</dd>
              </div>
            ))}
          </dl>
          <p role="status" className="history-status">{status}</p>
          {spaces.length === 0 ? (
            <div className="empty-state">
              <div className="empty-icon"><Inbox size={24} aria-hidden="true" /></div>
              <h2 className="empty-h">No spaces yet</h2>
              <a href="/dashboard" className="empty-btn"><Plus size={13} aria-hidden="true" />Create your first space</a>
            </div>
          ) : (
            <>
              <div className="toolbar">
                <div className="history-filters" role="group" aria-label="Filter spaces by type">
                  {filters.map(type => {
                    const { label, Icon } = type === 'all' ? { label: 'All', Icon: LayoutGrid } : spaceTypes[type];
                    return (
                      <button
                        type="button" key={type}
                        className={filter === type ? 'filter-pill active' : 'filter-pill'}
                        aria-pressed={filter === type}
                        onClick={() => setFilter(type)}
                      >
                        <Icon size={11} aria-hidden="true" />{label}
                      </button>
                    );
                  })}
                </div>
                <label className="search-wrap">
                  <Search size={12} aria-hidden="true" />
                  <input
                    className="search-inp" type="search" placeholder="Search spaces…" aria-label="Search spaces"
                    value={search} onChange={event => setSearch(event.target.value)}
                  />
                </label>
              </div>
              <div className="sessions-list">
                {visible.map(space => <SpaceCard key={space.id} space={space} onDelete={() => setSelected(space)} />)}
              </div>
              <p className="no-results" role="status">{visible.length === 0 ? 'No spaces match your search.' : ''}</p>
            </>
          )}
        </div>
      </main>
      {selected && <DeleteSpaceDialog space={selected} onDismiss={() => setSelected(null)} onDeleted={remove} />}
    </>
  );
}

const container = document.getElementById('history-root');
const payload = document.getElementById('history-data')?.textContent;
if (container && payload) {
  const data: HistoryData = JSON.parse(payload);
  createRoot(container).render(<StudyHistory {...data} />);
}
