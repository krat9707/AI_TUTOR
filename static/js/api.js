/* Same-origin API requests. Never forward session CSRF tokens to another origin. */
function axiomFetch(path, options = {}) {
  const url = new URL(path, window.location.origin);
  if (url.origin !== window.location.origin) {
    throw new Error('Axiom API requests must be same-origin');
  }
  const method = (options.method || 'GET').toUpperCase();
  const headers = new Headers(options.headers);
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const token = document.querySelector('meta[name="csrf-token"]')?.content;
    if (!token) throw new Error('Missing CSRF token; reload the page');
    headers.set('X-CSRF-Token', token);
  }
  return fetch(url, {...options, method, headers, credentials: 'same-origin', redirect: 'error'});
}

// Untrusted text in HTML text/attribute positions; never interpolate into JS code.
function axiomEscape(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
}

// Restrict Markdown preview/fallback to known inert HTML. Parse in an inert
// template and rebuild nodes instead of copying arbitrary attributes or markup.
function axiomMarkdown(value, options = {}, parse = (text, settings) => marked.parse(text, settings)) {
  const permitted = new Set(['p','br','hr','h1','h2','h3','h4','h5','h6','strong','b','em','i','s','del','blockquote','ul','ol','li','pre','code','table','thead','tbody','tr','th','td','a']);
  const template = document.createElement('template');
  template.innerHTML = parse(String(value ?? ''), options);
  const output = document.createElement('div');
  function copy(node, parent) {
    if (node.nodeType === Node.TEXT_NODE) {
      parent.appendChild(document.createTextNode(node.textContent));
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE || node.namespaceURI !== 'http://www.w3.org/1999/xhtml') return;
    const tag = node.localName;
    if (!permitted.has(tag)) return;
    const element = document.createElement(tag);
    if (tag === 'a') {
      try {
        const href = node.getAttribute('href');
        if (href) {
          const url = new URL(href, window.location.origin);
          if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
            element.href = url.href;
            element.rel = 'noopener noreferrer';
          }
        }
      } catch (_) { /* Invalid URL remains inert text. */ }
    }
    if (tag === 'code') {
      const cls = node.getAttribute('class') || '';
      if (/^language-[a-zA-Z0-9_+-]+$/.test(cls)) element.className = cls;
    }
    for (const child of node.childNodes) copy(child, element);
    parent.appendChild(element);
  }
  for (const child of template.content.childNodes) copy(child, output);
  return output.innerHTML;
}

const AXIOM_JOB_WAIT_MS = 15 * 60 * 1000;
async function axiomWaitForIngestion(sid, jobId, onStatus, { signal, timeoutMs = AXIOM_JOB_WAIT_MS, queueTimeoutMs } = {}) {
  const deadline = Date.now() + timeoutMs;
  const queueDeadline = queueTimeoutMs ? Date.now() + queueTimeoutMs : deadline;
  let started = false;
  let delay = 1000;
  while (Date.now() < deadline) {
    if (signal?.aborted) return {ok: false, status: 'cancelled'};
    try {
      const timeout = AbortSignal.timeout(10000);
      const response = await axiomFetch(`/api/session/${encodeURIComponent(sid)}/ingestion/${encodeURIComponent(jobId)}`,
        {signal: signal ? AbortSignal.any([signal, timeout]) : timeout});
      const data = await response.json();
      if ([401, 403, 404].includes(response.status)) return {ok: false, error: data.error || 'Processing status unavailable.'};
      if (response.ok) {
        onStatus?.(data.status);
        if (data.status === 'succeeded') return data.result || {ok: false, error: 'Processing result unavailable.'};
        if (['failed', 'cancelled'].includes(data.status)) {
          return {ok: false, status: data.status, error_code: data.error_code, error: data.error || 'Processing failed.'};
        }
        started ||= data.status === 'running' || data.attempts > 0;
        if (!started && data.status === 'queued' && Date.now() >= queueDeadline) {
          return {ok: false, pending: true, error: 'YouTube import is still queued. Check that the ingestion worker is running.'};
        }
      }
    } catch (_) { /* A transient network error does not cancel the durable job. */ }
    await new Promise(resolve => setTimeout(resolve, delay));
    delay = Math.min(5000, delay * 1.5);
  }
  return {ok: false, pending: true, error: 'Processing continues in the background. Reopen the session from History.'};
}

async function axiomSubmitUpload(sid, endpoint, formData, onStatus) {
  const path = `/api/session/${encodeURIComponent(sid)}/${endpoint}`;
  for (let retries = 0; ; retries += 1) {
    const response = await axiomFetch(path, {method: 'POST', body: formData, headers: {'Prefer': 'respond-async'}});
    const data = (await response.json().catch(() => null)) ?? {ok: false, error: 'Upload failed.'};
    if (response.status === 202 && data.job_id) return axiomWaitForIngestion(sid, data.job_id, onStatus);
    // These admission responses mean that the server did not create a job.
    if (retries === 2 || response.status !== 503 || !['upload_busy', 'ingestion_queue_full'].includes(data.error_code)) return data;
    const seconds = Number(response.headers.get('Retry-After'));
    if (!Number.isInteger(seconds) || seconds < 1 || seconds > 10) return data;
    await new Promise(resolve => setTimeout(resolve, 1000 * seconds + Math.floor(Math.random() * 250)));
  }
}
