import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const script = readFileSync(new URL('../static/js/api.js', import.meta.url), 'utf8');

function client(responses, clock = Date) {
  const calls = [];
  const context = vm.createContext({
    window: {location: {origin: 'https://axiom.example.test'}},
    document: {querySelector: () => ({content: 'fixture-csrf'})},
    URL, Headers, Date: clock, AbortSignal,
    setTimeout: callback => callback(),
    fetch: async (url, options) => {
      calls.push({url: String(url), options});
      if (!responses.length) throw new Error('Unexpected fetch');
      const [status, payload, headers] = responses.shift();
      return {status, ok: status >= 200 && status < 300, headers: new Headers(headers), json: async () => payload};
    },
  });
  vm.runInContext(script, context);
  return {context, calls};
}

test('audio submit uses CSRF and async preference, then reads durable job result', async () => {
  const {context, calls} = client([[202, {job_id: 'job-fixture'}], [200, {status: 'queued'}], [200, {status: 'running'}], [200, {status: 'succeeded', result: {ok: true, chunks: 3}}]]);
  const statuses = [];
  const result = await context.axiomSubmitUpload('sid-fixture', 'upload_audio', {}, status => statuses.push(status));
  assert.equal(result.chunks, 3);
  assert.deepEqual(statuses, ['queued', 'running', 'succeeded']);
  assert.equal(calls[0].options.method, 'POST');
  assert.match(calls[0].url, /\/upload_audio$/);
  assert.equal(calls[0].options.headers.get('Prefer'), 'respond-async');
  assert.equal(calls[0].options.headers.get('X-CSRF-Token'), 'fixture-csrf');
  assert.equal(calls[1].options.method, 'GET');
  assert.equal(calls[1].options.headers.get('X-CSRF-Token'), null);
  assert.match(calls[1].url, /\/ingestion\/job-fixture$/);
});

test('failed jobs preserve their error and recovery code', async () => {
  const {context, calls} = client([[202, {job_id: 'job-fixture'}],
    [200, {status: 'failed', error_code: 'QUOTA_EXHAUSTED', error: 'Transcript quota exhausted.'}]]);
  const result = await context.axiomSubmitUpload('sid-fixture', 'upload_doc', {});
  assert.equal(result.ok, false);
  assert.equal(result.error, 'Transcript quota exhausted.');
  assert.equal(result.error_code, 'QUOTA_EXHAUSTED');
  assert.equal(calls.length, 2);
});

test('a busy upload retries the same form before polling the one accepted job', async () => {
  const busy = [503, {ok: false, error_code: 'ingestion_queue_full'}, {'Retry-After': '5'}];
  const {context, calls} = client([busy, [202, {job_id: 'job-fixture'}],
    [200, {status: 'succeeded', result: {ok: true}}]]);
  const form = {};
  const result = await context.axiomSubmitUpload('sid-fixture', 'upload_doc', form);
  assert.equal(result.ok, true);
  assert.deepEqual(calls.map(call => call.options.method), ['POST', 'POST', 'GET']);
  assert.equal(calls[1].options.body, form);
});

test('the client bounds admission retries and does not retry an uncertain submission', async () => {
  const busy = [503, {ok: false, error_code: 'upload_busy'}, {'Retry-After': '1'}];
  const overloaded = client([busy, busy, busy]);
  const busyResult = await overloaded.context.axiomSubmitUpload('sid-fixture', 'upload_doc', {});
  assert.equal(busyResult.error_code, 'upload_busy');
  assert.equal(overloaded.calls.length, 3);

  const uncertain = client([[503, {ok: false, error_code: 'database_busy'}, {'Retry-After': '1'}]]);
  await uncertain.context.axiomSubmitUpload('sid-fixture', 'upload_doc', {});
  assert.equal(uncertain.calls.length, 1);
});

test('cross-origin requests never send credentials or CSRF tokens', () => {
  const {context, calls} = client([]);
  assert.throws(() => context.axiomFetch('https://other.example.test/api', {method: 'POST'}), /same-origin/);
  assert.equal(calls.length, 0);
});

test('an unclaimed YouTube job can stop waiting while remaining queued', async () => {
  let now = 0;
  const {context, calls} = client([[200, {status: 'queued', attempts: 0}]], {
    now: () => { const previous = now; now += 50; return previous; },
  });
  const result = await context.axiomWaitForIngestion('sid-fixture', 'job-fixture', undefined, {queueTimeoutMs: 100});
  assert.equal(result.pending, true);
  assert.match(result.error, /worker is running/);
  assert.equal(calls.length, 1);
});
