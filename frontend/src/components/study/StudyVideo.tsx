import { AlignLeft, ChevronRight, Lightbulb, Loader, MessageSquare } from 'lucide-react';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { requestMutation } from '../../api/client';
import type { StudyAPI, TranscriptChunk } from '../../api/study';
import { Dots, GenerateButton, StudyDialog, StudyMarkdown, useStudyAction, type Toast } from './StudyControls';

const playerOrigin = 'https://www.youtube.com';

function groupTranscript(chunks: TranscriptChunk[]) {
  const groups: TranscriptChunk[] = [];
  for (const chunk of chunks) {
    const start = Number(chunk.start);
    if (!Number.isFinite(start) || start < 0 || typeof chunk.text !== 'string') continue;
    const group = groups.at(-1);
    if (group && start - group.start <= 25) group.text += ' ' + chunk.text;
    else groups.push({ start, text: chunk.text });
  }
  return groups;
}

function timestamp(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  const remainder = String(Math.floor(seconds % 60)).padStart(2, '0');
  return hours ? hours + ':' + String(minutes % 60).padStart(2, '0') + ':' + remainder : minutes + ':' + remainder;
}

function ProviderKey({ close, toast }: { close: () => void; toast: Toast }) {
  const [error, setError] = useState('');
  const { busy, run } = useStudyAction(setError);
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const key = String(new FormData(event.currentTarget).get('key') ?? '').trim();
    if (!key) { setError('Please enter a valid API key.'); return; }
    void run(async () => {
      setError('');
      const response = await requestMutation('/api/user/supadata_key', 'POST', { key });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || 'Failed to save API key.');
      close();
      toast('API key saved.');
    });
  }

  return <StudyDialog id="supadata-modal" title="Supadata key" busy={busy} onClose={close}>
    <p className="sub">Use your own Supadata key for future YouTube imports.</p>
    <form className="mf" onSubmit={save}>
      {error && <p className="study-dialog-error" role="alert">{error}</p>}
      <input type="password" name="key" className="study-provider-key" aria-label="Supadata API key" maxLength={200}
        placeholder="Enter Supadata API Key" autoComplete="off" autoFocus />
      <div className="mactions">
        <button type="button" className="mbtn mbtn-cancel" disabled={busy} onClick={close}>Cancel</button>
        <button id="supadata-save-btn" type="submit" className="mbtn mbtn-go" disabled={busy}>{busy ? 'Saving…' : 'Save key'}</button>
      </div>
    </form>
  </StudyDialog>;
}

export function StudyVideo({ id, title, api, toast, onConcept, clearExplanations }: {
  id: string; title: string; api: StudyAPI; toast: Toast; onConcept: (name: string) => void; clearExplanations: () => void;
}) {
  const iframe = useRef<HTMLIFrameElement>(null);
  const [tab, setTab] = useState<'transcript' | 'concepts'>('transcript');
  const [groups, setGroups] = useState<TranscriptChunk[]>([]);
  const [loading, setLoading] = useState(true);
  const [seeked, setSeeked] = useState<number>();
  const [concepts, setConcepts] = useState<string[]>([]);
  const [keyOpen, setKeyOpen] = useState(false);
  const { busy, run } = useStudyAction(toast);
  const playerParams = new URLSearchParams({ rel: '0', enablejsapi: '1', origin: location.origin });

  useEffect(() => {
    const controller = new AbortController();
    api.transcript(controller.signal)
      .then(data => { if (!controller.signal.aborted) setGroups(groupTranscript(data.chunks || [])); })
      .catch(() => { if (!controller.signal.aborted) setGroups([]); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api]);

  function seek(seconds: number) {
    if (!iframe.current?.contentWindow) return;
    iframe.current.contentWindow.postMessage(JSON.stringify({
      event: 'command', func: 'seekTo', args: [Math.floor(seconds), true],
    }), playerOrigin);
    setSeeked(seconds);
  }

  async function extract(force: boolean) {
    await run(async () => {
      const data = await api.post<{ concepts: string[] }>('key_concepts', { force });
      if (!data.concepts?.length) throw new Error('Could not extract concepts.');
      setConcepts(data.concepts);
      clearExplanations();
      toast(data.concepts.length + ' key concepts extracted!');
    });
  }

  return <>
    {id && <div className="yt-area"><div className="yt-embed">
      <iframe id="yt-iframe" ref={iframe} src={playerOrigin + '/embed/' + id + '?' + playerParams}
        referrerPolicy="strict-origin-when-cross-origin"
        title={title || 'YouTube video'} allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowFullScreen />
    </div></div>}
    <div className="transcript-area">
      <div className="tr-tabs">
        <button type="button" className={tab === 'transcript' ? 'tr-tab active' : 'tr-tab'} data-tr="transcript"
          aria-pressed={tab === 'transcript'} onClick={() => setTab('transcript')}><AlignLeft aria-hidden="true" />Transcript</button>
        <button type="button" className={tab === 'concepts' ? 'tr-tab active' : 'tr-tab'} data-tr="concepts"
          aria-pressed={tab === 'concepts'} onClick={() => setTab('concepts')}><Lightbulb aria-hidden="true" />Key Concepts</button>
        <button type="button" className="tr-tab" onClick={() => setKeyOpen(true)}>Supadata key</button>
        {id && <a className="tr-tab study-watch-link" href={playerOrigin + '/watch?v=' + id}
          target="_blank" rel="noopener noreferrer">Watch on YouTube</a>}
      </div>
      <div className="tr-content" id="transcript-list">
        {tab === 'transcript' ? <>
          {loading && <div className="tr-empty"><Loader size={20} aria-hidden="true" /><p>Loading transcript…</p></div>}
          {!loading && !groups.length && <div className="tr-empty"><MessageSquare aria-hidden="true" /><p>No transcript available for this video.</p></div>}
          {groups.map((group, index) => <button type="button" key={index} className={'tr-item' + (seeked === group.start ? ' active' : '')}
            data-start={group.start} onClick={() => seek(group.start)}>
            <span className="tr-ts">{timestamp(group.start)}</span><span className="tr-text">{group.text}</span>
          </button>)}
        </> : concepts.length ? <>
          <div className="study-concepts-header">
            <span>{concepts.length} concepts</span>
            <button type="button" disabled={busy} onClick={() => void extract(true)}>↺ Regenerate</button>
          </div>
          <div className="kc-grid">
            {concepts.map((concept, index) => <button type="button" className="kc-btn" onClick={() => onConcept(concept)} key={index}>
              <span className="kc-dot" /><span className="kc-label">{concept}</span><ChevronRight size={12} className="kc-arrow" aria-hidden="true" />
            </button>)}
          </div>
        </> : <div className="tr-empty">
          <Lightbulb aria-hidden="true" /><p>Extract key concepts from this content.</p>
          <GenerateButton id="gen-concepts-btn" className="study-concepts-generate" title="Extract Key Concepts"
            busy={busy} onClick={() => void extract(false)} />
        </div>}
      </div>
    </div>
    {keyOpen && <ProviderKey close={() => setKeyOpen(false)} toast={toast} />}
  </>;
}

type Explanation = { explanation: string; explanation_html?: string };

export function StudyConcept({ name, load }: { name: string; load: (name: string) => Promise<Explanation> }) {
  const [explanation, setExplanation] = useState<Explanation>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let mounted = true;
    load(name).then(result => {
      if (mounted) setExplanation(result);
    }).catch(reason => {
      if (mounted) setError(reason instanceof Error ? reason.message : 'Please try again.');
    });
    return () => { mounted = false; };
  }, [name, load, attempt]);

  return <div className="concept-detail">
    <div className="concept-detail-header">
      <div className="concept-detail-icon"><Lightbulb size={18} aria-hidden="true" /></div>
      <h3 className="concept-detail-title">{name}</h3>
    </div>
    <div className="concept-detail-body">
      {explanation ? <StudyMarkdown className="sum-body markdown-body" html={explanation.explanation_html} text={explanation.explanation} /> :
        error ? <div className="tr-empty study-explanation-error">
          <p>Could not generate explanation. {error}</p>
          <button type="button" className="gen-btn concept-retry"
            onClick={() => { setError(''); setAttempt(value => value + 1); }}>↺ Retry</button>
        </div> : <div className="concept-loading" role="status"><Dots /><p>Generating explanation…</p></div>}
    </div>
  </div>;
}
