import { LoaderCircle, X } from 'lucide-react';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { mutate } from '../api/client';
import { createSpace } from './CreateSpace';

type JobResult = { ok: boolean; pending?: boolean; status?: string; error?: string; error_code?: string };
type Action = 'submit' | 'retry' | 'check';

declare function axiomWaitForIngestion(
  sid: string, jobId: string, onStatus: (status: string) => void,
  options: { signal: AbortSignal; queueTimeoutMs: number; timeoutMs: number },
): Promise<JobResult>;

const keyErrors = new Set(['QUOTA_EXHAUSTED', 'USER_KEY_EXHAUSTED', 'USER_KEY_INVALID']);

export function YouTubeImport({ url, dismiss }: { url: string; dismiss: () => void }) {
  const [message, setMessage] = useState('Creating YouTube space…');
  const [failure, setFailure] = useState<{ action: Action; keyRequired?: boolean }>();
  const session = useRef<{ sid?: string; jobId?: string }>({});
  const operation = useRef<AbortController>(null);

  async function run(action: Action, key?: string) {
    const controller = new AbortController();
    operation.current?.abort();
    operation.current = controller;
    setFailure(undefined);
    try {
      if (key) {
        setMessage('Saving your Supadata key…');
        const response = await mutate('/api/user/supadata_key', 'POST', { key });
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.error || 'Could not save the Supadata key.');
      }
      if (controller.signal.aborted) return;
      const current = session.current;
      current.sid ||= await createSpace('YouTube Video', 'youtube');
      if (controller.signal.aborted) return;
      const path = '/api/session/' + encodeURIComponent(current.sid);
      if (action !== 'check') {
        setMessage(action === 'retry' ? 'Retrying YouTube import…' : 'Submitting YouTube link…');
        const receipt = await (action === 'retry'
          ? mutate(path + '/ingestion/' + encodeURIComponent(current.jobId!) + '/retry', 'POST')
          : mutate(path + '/add_youtube', 'POST', { url }));
        const result = await receipt.json();
        if (!receipt.ok || !result.ok || typeof result.job_id !== 'string') {
          throw new Error(result.error || 'Could not queue the YouTube transcript.');
        }
        current.jobId = result.job_id;
      }
      if (controller.signal.aborted) return;
      setMessage(action === 'check' ? 'Checking YouTube import…' : 'YouTube import queued…');
      const result = await axiomWaitForIngestion(current.sid, current.jobId!, status => {
        if (controller.signal.aborted) return;
        if (status === 'queued') setMessage('YouTube import queued…');
        if (status === 'running') setMessage('Extracting the YouTube transcript…');
      }, { signal: controller.signal, queueTimeoutMs: 45_000, timeoutMs: 5 * 60_000 });
      if (controller.signal.aborted) return;
      if (result.ok) {
        setMessage('Opening YouTube space…');
        location.assign('/session/' + encodeURIComponent(current.sid));
        return;
      }
      setMessage(result.error || 'Could not finish the YouTube import.');
      setFailure({
        action: result.status === 'failed' ? 'retry' : 'check',
        keyRequired: keyErrors.has(result.error_code || ''),
      });
    } catch (error) {
      if (controller.signal.aborted) return;
      setMessage(error instanceof Error ? error.message : 'Could not finish the YouTube import.');
      setFailure({ action, keyRequired: !!key });
    }
  }

  useEffect(() => {
    void run('submit');
    return () => operation.current?.abort();
  }, [url]);

  function retry(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!failure) return;
    const key = failure.keyRequired ? String(new FormData(event.currentTarget).get('supadataKey') || '').trim() : undefined;
    if (failure.keyRequired && !key) return;
    void run(failure.action, key);
  }

  return <aside className="youtube-import-toast" aria-label="YouTube import">
    <div className="youtube-import-header">
      {!failure && <LoaderCircle className="spin" aria-hidden="true" />}
      <p role="status">{message}</p>
      <button type="button" onClick={dismiss} aria-label="Dismiss YouTube import"><X aria-hidden="true" /></button>
    </div>
    {failure && <form onSubmit={retry}>
      {failure.keyRequired && <input type="password" name="supadataKey" placeholder="Supadata API key"
        aria-label="Supadata API key" maxLength={200} autoComplete="off" required />}
      <button type="submit">
        {failure.keyRequired ? 'Save key and retry' : failure.action === 'check' ? 'Check progress' : 'Retry import'}
      </button>
    </form>}
  </aside>;
}
