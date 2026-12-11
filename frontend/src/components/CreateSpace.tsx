import { useEffect, useRef, useState, type FormEvent } from 'react';
import { AudioLines, BookOpen, ClipboardList, FileUp, Play, X } from 'lucide-react';
import { mutate } from '../api/client';
import { Recorder } from './Recorder';

export const sources = {
  upload: { label: 'Upload file', Icon: FileUp },
  youtube: { label: 'YouTube', Icon: Play },
  text: { label: 'Paste text', Icon: ClipboardList },
  audio: { label: 'Audio', Icon: AudioLines },
  topic: { label: 'Study a topic', Icon: BookOpen },
};
export type Source = keyof typeof sources;
export type Selection = { source: Source; file?: File };

declare function axiomSubmitUpload(
  id: string, endpoint: string, data: FormData, status: (value: string) => void,
): Promise<{ ok: boolean; error?: string }>;

export function fileSource(file: File): Selection {
  return { file, source: /\.(mp3|wav|m4a|ogg|flac|webm|mp4|mpeg|mpga)$/i.test(file.name) ? 'audio' : 'upload' };
}

function fileTitle(file?: File) {
  return file?.name.replace(/\.[^.]+$/, '').replace(/[-_]/g, ' ').slice(0, 200) || '';
}

function validVideo(value: string) {
  try {
    const url = new URL(value);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) return false;
    const path = url.pathname.replace(/\/+$/, '');
    if (url.hostname === 'youtu.be') return /^\/[\w-]{11}$/.test(path);
    if (!/^(www\.|m\.|music\.)?youtube\.com$/.test(url.hostname)) return false;
    return path === '/watch' ? /^[\w-]{11}$/.test(url.searchParams.get('v') || '') :
      /^\/(shorts|live|embed)\/[\w-]{11}$/.test(path);
  } catch {
    return false;
  }
}

export async function createSpace(topic: string, type: string, details = {}): Promise<string> {
  const response = await mutate('/api/session/create', 'POST', {
    topic, content_type: type, time_available: '5-10 hrs/week', knowledge_level: 'intermediate',
    learning_style: type === 'audio' ? 'listening' : type === 'youtube' ? 'visual' : 'reading',
    ...details,
  });
  const data = await response.json();
  if (!response.ok || !data.sid) throw new Error(data.error || 'Could not create a space.');
  return data.sid;
}

function AudioPreview({ file }: { file: File }) {
  const [url, setUrl] = useState('');
  useEffect(() => {
    const objectUrl = URL.createObjectURL(file);
    setUrl(objectUrl);
    return () => URL.revokeObjectURL(objectUrl);
  }, [file]);
  return <audio controls src={url || undefined} />;
}

export function CreateSpace({ selection, close }: { selection: Selection; close: () => void }) {
  const { source } = selection;
  const dialog = useRef<HTMLDialogElement>(null);
  const [file, setFile] = useState(selection.file);
  const [title, setTitle] = useState(fileTitle(file));
  const [record, setRecord] = useState(false);
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const [created, setCreated] = useState<{ id: string; type: string }>();
  const [queued, setQueued] = useState(false);
  const submitting = !!pending && !queued;
  const audio = source === 'audio';
  const upload = source === 'upload';
  useEffect(() => { dialog.current?.showModal(); }, []);

  function pick(next?: File) {
    setError('');
    setFile(next);
    if (!created || audio) setTitle(fileTitle(next));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const fields = new FormData(event.currentTarget);
    const read = (key: string) => String(fields.get(key) || '').trim();
    const url = read('url');
    const text = read('text');
    let material = file;
    let topic = title.trim();
    if (source === 'youtube') {
      if (!validVideo(url)) return setError('Enter a valid YouTube video URL.');
      topic = 'YouTube Video';
    }
    if (source === 'text') {
      if (!text) return setError('Paste some text to study.');
      topic ||= 'Pasted Content';
      material = new File([text], 'notes.txt', { type: 'text/plain' });
    }
    if (audio) topic ||= 'Audio Lecture';
    if (upload || audio) {
      if (!material) return setError('Choose a file or recording first.');
      if (audio ? fileSource(material).source !== 'audio' : !/\.(pdf|txt)$/i.test(material.name)) {
        return setError(audio ? 'Choose a supported audio file.' : 'Choose a PDF or TXT file.');
      }
    }
    if (material && (!material.size || material.size > (audio ? 25000000 : 32 * 1024 * 1024))) {
      return setError(audio ? 'Choose a nonempty recording up to 25 MB.' : 'Choose a nonempty file up to 32 MB.');
    }
    if (!topic) return setError('Enter a title.');
    const type = upload ? (/\.pdf$/i.test(material!.name) ? 'pdf' : 'text') : source;
    if (created && created.type !== type) return setError('Retry with the same file type or create another space.');
    setError('');
    setQueued(false);
    setPending('Creating space…');
    try {
      const id = created?.id || await createSpace(topic, type, {
        category: read('category'), knowledge_level: read('level') || 'intermediate', learning_goal: read('goal'),
      });
      setCreated({ id, type });
      if (source === 'youtube') {
        setPending('Submitting link…');
        const response = await mutate('/api/session/' + id + '/add_youtube', 'POST', { url });
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.error || 'Could not submit link.');
      } else if (material) {
        const body = new FormData();
        const extension = material.name.split('.').pop()!.toLowerCase();
        const filename = material.name.length <= 180 && /^[a-zA-Z0-9]/.test(material.name)
          ? material.name : 'source.' + extension;
        body.append(audio ? 'audio' : 'file', material, filename);
        if (audio) body.append('title', topic);
        setPending('Uploading…');
        const result = await axiomSubmitUpload(id, audio ? 'upload_audio' : 'upload_doc', body,
          status => {
            setQueued(true);
            setPending(status === 'queued' ? 'Queued for processing…' : audio ? 'Transcribing…' : 'Processing…');
          });
        if (!result.ok) throw new Error(result.error || 'Upload failed.');
      }
      if (dialog.current?.open) location.assign('/session/' + id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not start this space. Check History.');
      setPending('');
    }
  }

  return <dialog ref={dialog} onClose={() => created ? location.reload() : close()} aria-labelledby="source-title"
    onCancel={event => { if (submitting) event.preventDefault(); }}
    onDragOver={event => event.preventDefault()}
    onDrop={event => {
      event.preventDefault();
      if ((audio || upload) && !record && !pending && !created) pick(event.dataTransfer.files[0]);
    }}>
    <form onSubmit={submit}>
      <header><h2 id="source-title">{sources[source].label}</h2>
        <button type="button" aria-label="Close" disabled={submitting} onClick={() => dialog.current?.close()}><X /></button>
      </header>
      <fieldset disabled={!!pending}>
        {source === 'youtube' && <label>YouTube URL<input autoFocus name="url" type="url" maxLength={2048} required placeholder="https://youtu.be/…" /></label>}
        {audio && <div className="modes">{['Upload audio', 'Record voice'].map((label, i) =>
          <button key={label} type="button" aria-pressed={record === !!i} onClick={() => {
            if (record !== !!i) { setRecord(!!i); pick(); }
          }}>{label}</button>)}</div>}
        {(audio || upload) && (file ? <>
          <div className="picked">{file.name}
            <button type="button" aria-label="Remove file" onClick={() => pick()}><X /></button>
          </div>
          {audio && <AudioPreview file={file} />}
        </> : record ? <Recorder onReady={pick} /> :
          <label className="drop"><FileUp />{audio ? 'Drop audio here or browse' : 'Drop a PDF or TXT here or browse'}
            <input type="file" aria-label={audio ? 'Audio file' : 'Document file'}
              accept={audio ? 'audio/*,.mp4,.webm' : created ? created.type === 'pdf' ? '.pdf' : '.txt' : '.pdf,.txt'}
              onChange={event => pick(event.target.files?.[0])} />
          </label>)}
        {source !== 'youtube' && <label>{source === 'topic' ? 'Topic' : 'Title'}
          <input readOnly={!!created && !audio} value={title} maxLength={200} onChange={event => setTitle(event.target.value)}
            autoFocus={source === 'topic' || source === 'text'} required={source === 'topic'} />
        </label>}
        {source === 'text' && <label>Content<textarea name="text" rows={6} required placeholder="Paste your text here…" /></label>}
        {source === 'topic' && <>
          <label>Category<select name="category"><option value="">Select…</option>
            {['Computer Science','Mathematics','Science','History','Language','Business','Other'].map(c => <option key={c}>{c}</option>)}
          </select></label>
          <label>Level<select name="level" defaultValue="intermediate">
            {['Beginner','Intermediate','Advanced'].map(level => <option value={level.toLowerCase()} key={level}>{level}</option>)}
          </select></label>
          <label>Learning goal<input name="goal" placeholder="What would you like to achieve?" /></label>
        </>}
        {error && <p role="alert">{error}</p>}
        <button className="primary" aria-live="polite" disabled={(audio || upload) && !file}>
          {pending || (audio ? 'Transcribe & study' : 'Start learning')}
        </button>
      </fieldset>
      {created && !submitting && <a href={'/session/' + created.id}>Open saved space</a>}
    </form>
  </dialog>;
}
