/* Follow a pending source job on a reopened study session. */
const ingestionSessionId = document.currentScript?.dataset.sessionId;
window.addEventListener('DOMContentLoaded', async () => {
  if (!ingestionSessionId) return;
  let data;
  try {
    const response = await axiomFetch(`/api/session/${encodeURIComponent(ingestionSessionId)}/data`);
    if (!response.ok) return;
    data = await response.json();
  } catch (_) { return; }
  const job = data.ingestion;
  if (!job || !['queued', 'running', 'failed'].includes(job.status)) return;
  const banner = document.createElement('div');
  banner.style.cssText = 'position:fixed;z-index:8000;bottom:14px;left:50%;transform:translateX(-50%);max-width:calc(100% - 28px);background:#282828;color:#fff;padding:12px 16px;border-radius:10px;font:13px system-ui,sans-serif;text-align:center;box-shadow:0 2px 12px #0003';
  const message = document.createElement('div');
  message.setAttribute('role', 'status');
  banner.append(message);
  document.body.appendChild(banner);
  const labels = {
    audio: ['Audio queued…', 'Transcribing audio…'],
    document: ['Document queued…', 'Processing document…'],
    youtube: ['YouTube import queued…', 'Fetching the YouTube transcript…']
  };
  const statusText = status => {
    const [queued, running] = labels[job.source_kind] || labels.document;
    if (status === 'queued' || status === 'running') message.textContent = status === 'queued' ? queued : running;
  };
  const isYouTube = job.source_kind === 'youtube';

  async function follow(jobId, status) {
    statusText(status);
    const result = await axiomWaitForIngestion(
      ingestionSessionId, jobId, statusText, isYouTube ? {queueTimeoutMs: 45_000, timeoutMs: 5 * 60_000} : undefined,
    );
    if (result.ok) {
      location.reload();
      return;
    }
    message.textContent = result.error || 'Processing failed.';
    if (!isYouTube) return;
    if (result.pending) {
      const check = document.createElement('button');
      check.type = 'button';
      check.textContent = 'Check progress';
      check.addEventListener('click', () => {
        check.remove();
        message.textContent = 'Checking YouTube import…';
        void follow(jobId);
      });
      banner.append(check);
    } else if (result.status === 'failed') {
      retryForm(jobId, result.error_code);
    }
  }

  function retryForm(jobId, errorCode) {
    const form = document.createElement('form');
    form.style.cssText = 'display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:8px;margin-top:8px';
    const keyRequired = ['QUOTA_EXHAUSTED', 'USER_KEY_EXHAUSTED', 'USER_KEY_INVALID'].includes(errorCode);
    const key = document.createElement('input');
    if (keyRequired) {
      key.type = 'password';
      key.setAttribute('aria-label', 'Supadata API key');
      key.placeholder = 'Supadata API key';
      key.autocomplete = 'off';
      key.required = true;
      key.maxLength = 200;
      form.append(key);
    }
    const retry = document.createElement('button');
    retry.type = 'submit';
    retry.textContent = keyRequired ? 'Save key and retry' : 'Retry import';
    form.append(retry);
    banner.append(form);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      retry.disabled = true;
      try {
        if (keyRequired) {
          const saved = await axiomFetch('/api/user/supadata_key', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({key: key.value.trim()})
          });
          if (!saved.ok) {
            message.textContent = (await saved.json()).error || 'Could not save the Supadata key.';
            return;
          }
          key.value = '';
        }
        const path = '/api/session/' + encodeURIComponent(ingestionSessionId) + '/ingestion/' + encodeURIComponent(jobId) + '/retry';
        const response = await axiomFetch(path, {method: 'POST'});
        const receipt = await response.json();
        if (response.status === 202 && typeof receipt.job_id === 'string') {
          form.remove();
          void follow(receipt.job_id, receipt.status);
        } else {
          message.textContent = receipt.error || 'Could not retry the import.';
        }
      } catch (_) {
        message.textContent = 'Unable to retry the import. Please try again.';
      } finally {
        retry.disabled = false;
      }
    });
  }

  await follow(job.job_id, job.status);
});
