import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';

const packages = new URL('./node_modules/', import.meta.url);
const pdfVersion = JSON.parse(readFileSync(new URL('pdfjs-dist/package.json', packages))).version;
const pdfCdn = `https://cdn.jsdelivr.net/npm/pdfjs-dist@${pdfVersion}/`;
const scripts = new Map([
  ['https://cdnjs.cloudflare.com/ajax/libs/gsap/3.12.5/gsap.min.js', 'gsap/dist/gsap.min.js'],
  ['https://cdnjs.cloudflare.com/ajax/libs/gsap/3.12.5/CustomEase.min.js', 'gsap/dist/CustomEase.min.js'],
  ['https://cdnjs.cloudflare.com/ajax/libs/marked/9.1.6/marked.min.js', 'marked/marked.min.js'],
  ['https://unpkg.com/lucide@latest/dist/umd/lucide.min.js', 'lucide/dist/umd/lucide.min.js'],
  ['https://cdn.jsdelivr.net/npm/lucide@latest/dist/umd/lucide.min.js', 'lucide/dist/umd/lucide.min.js'],
]);

test.beforeEach(async ({ context, baseURL }) => {
  await context.route('**/*', route => {
    const url = route.request().url();
    if (new URL(url).origin === baseURL) return route.continue();

    const pdfAsset = url.startsWith(pdfCdn) ? url.slice(pdfCdn.length) : '';
    const packagePath = scripts.get(url) ?? (
      /^(legacy\/build|cmaps|iccs|standard_fonts|wasm)\/[\w.-]+$/.test(pdfAsset)
        ? `pdfjs-dist/${pdfAsset}` : null
    );
    if (!packagePath) return route.abort();
    return route.fulfill({
      path: fileURLToPath(new URL(packagePath, packages)),
      headers: { 'access-control-allow-origin': '*' },
    });
  });
});

async function register(page) {
  await page.goto('/register');
  const csrf = page.locator('meta[name="csrf-token"]');
  const username = `fixture-${randomUUID()}`;
  const result = await page.request.post('/api/auth/register', {
    headers: { 'X-CSRF-Token': await csrf.getAttribute('content') },
    data: { username, email: `${username}@example.test`, password: 'fixture-password' },
  });
  await expect(result).toBeOK();
  await page.goto('/history');
  return { 'X-CSRF-Token': await csrf.getAttribute('content') };
}

async function createSession(page, headers, topic, contentType) {
  const response = await page.request.post('/api/session/create', {
    headers, data: { topic, content_type: contentType },
  });
  await expect(response).toBeOK();
  return (await response.json()).sid;
}

test('History filters six session modes and keeps each account private', async ({ page }) => {
  const headers = await register(page);
  const sessions = [
    ['Revision', 'chat'], ['Lab notes', 'text'], ['Geometry', 'topic'],
    ['Field recording', 'audio'], ['Algebra lecture', 'youtube'], ['Algebra notes', 'pdf'],
  ];
  const ids = [];
  for (const [title, mode] of sessions) ids.push(await createSession(page, headers, title, mode));

  // Create a private session as a second account, then restore the owner's session.
  const ownerCookies = await page.context().cookies();
  await page.context().clearCookies();
  const otherHeaders = await register(page);
  const privateId = await createSession(page, otherHeaders, 'Algebra private', 'pdf');
  const forbidden = await page.request.get(`/session/${ids.at(-1)}`);
  expect(forbidden.status()).toBe(404);
  await page.context().clearCookies();
  await page.context().addCookies(ownerCookies);

  await page.goto('/history');
  const cards = page.locator('.s-card:visible .s-topic');
  await expect(cards).toHaveText(sessions.toReversed().map(([title]) => title));
  await expect(page.locator('#stat-total')).toHaveText('6');
  await expect(page.locator('#stat-yt')).toHaveText('1');
  await expect(page.locator('#stat-other')).toHaveText('3');
  expect((await page.request.get(`/session/${privateId}`)).status()).toBe(404);

  const search = page.getByPlaceholder('Search spaces…');
  await search.fill('Algebra');
  await expect(cards).toHaveText(['Algebra notes', 'Algebra lecture']);
  await page.getByRole('button', { name: 'PDF', exact: true }).click();
  await expect(cards).toHaveText(['Algebra notes']);
  await search.fill('private');
  await expect(page.getByText('No spaces match your search.')).toBeVisible();
  await expect(page.locator('#stat-total')).toHaveText('6');
});

test('PDF upload survives reopen with correctly placed highlights and OCR fallback', async ({ context, page }) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const headers = await register(page);
  const sid = await createSession(page, headers, 'Browser fixture PDF', 'pdf');
  const sessionPath = `/api/session/${sid}`;
  const fixture = await page.request.get('/_fixtures/lecture.pdf');
  await expect(fixture).toBeOK();
  const upload = await page.request.post(`${sessionPath}/upload_doc`, {
    headers: { ...headers, Prefer: 'respond-async' },
    multipart: { file: { name: 'lecture.pdf', mimeType: 'application/pdf', buffer: await fixture.body() } },
  });
  expect(upload.status()).toBe(202);
  const { job_id: jobId, status } = await upload.json();
  expect(status).toBe('queued');
  await expect.poll(async () => {
    const response = await page.request.get(`${sessionPath}/ingestion/${jobId}`);
    return (await response.json()).status;
  }).toBe('succeeded');

  await page.goto('/history');
  await page.getByRole('link', { name: /Browser fixture PDF/ }).click();
  await expect(page.locator('#total-pages')).toHaveText('2');
  const first = page.locator('#pdf-page-1');
  await expect(first.locator('.pdf-ann-layer')).toBeAttached();
  await expect(first.locator('canvas')).toBeVisible();
  const line = first.getByText('Fixture first page');
  await line.dblclick({ position: { x: 15, y: 8 } });
  const toolbar = page.locator('#sel-toolbar.visible');
  await expect(toolbar).toBeVisible();
  const saved = page.waitForResponse(response => (
    response.url().endsWith(`${sessionPath}/annotations`) && response.request().method() === 'POST'
  ));
  await toolbar.getByTitle('Yellow').click();
  const response = await saved;
  expect(response.ok()).toBe(true);
  const [annotation] = response.request().postDataJSON().annotations;
  expect(annotation.text).toBe('Fixture');
  expect(annotation.rects.length).toBeGreaterThan(0);
  for (const rect of annotation.rects) {
    expect(rect.w).toBeLessThan(0.3);
    expect(rect.h).toBeLessThan(0.1);
  }
  await expect(first.locator('.pdf-highlight')).toBeVisible();
  await page.getByTitle('Zoom in').click();
  await expect(page.locator('#zoom-label')).toHaveText('117%');
  await expect(first.locator('.pdf-highlight')).toBeVisible();
  await page.reload();
  await expect(first.locator('.pdf-highlight')).toBeVisible();

  await page.getByTitle('Next', { exact: true }).click();
  const rotated = page.locator('#pdf-page-2 .pdf-text-layer[data-main-rotation="90"]');
  await expect(rotated.getByText('Fixture rotated page')).toBeVisible();
  await page.locator('#vt-ocr').click();
  await expect(page.locator('#ocr-view')).toContainText('Fixture first page');

  await context.route(`${pdfCdn}legacy/build/pdf.min.mjs`, route => route.abort());
  await page.reload();
  await page.getByRole('button', { name: 'View OCR output instead' }).click();
  await expect(page.locator('#ocr-view')).toContainText('Fixture first page');
  expect(errors).toEqual([]);
});
