/* Resume the status of an unfinished document on a reopened study session. */
window.addEventListener('DOMContentLoaded', async () => {
  if (typeof SESSION_ID === 'undefined') return;
  let data;
  try {
    const response = await axiomFetch(`/api/session/${encodeURIComponent(SESSION_ID)}/data`);
    if (!response.ok) return;
    data = await response.json();
  } catch (_) { return; }
  const job = data.ingestion;
  if (!job || !['queued', 'running', 'failed'].includes(job.status)) return;
  const banner = document.createElement('div');
  banner.setAttribute('role', 'status');
  banner.style.cssText = 'position:fixed;z-index:8000;bottom:14px;left:50%;transform:translateX(-50%);max-width:calc(100% - 28px);background:#282828;color:#fff;padding:12px 16px;border-radius:10px;font:13px system-ui,sans-serif;text-align:center;box-shadow:0 2px 12px #0003';
  document.body.appendChild(banner);
  if (job.status === 'failed') {
    banner.textContent = 'Document processing failed. Your previous material has not been replaced.';
    return;
  }
  const statusText = status => {
    banner.textContent = status === 'queued' ? 'Document queued; waiting for a worker…' : 'Processing document in the background…';
  };
  statusText(job.status);
  const result = await axiomWaitForIngestion(SESSION_ID, job.job_id, statusText);
  if (result.ok) location.reload();
  else banner.textContent = result.error || 'Document processing failed.';
});
