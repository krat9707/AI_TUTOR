import { randomUUID } from 'node:crypto';
import { expect, test } from '@playwright/test';

test.beforeEach(async ({ context, baseURL }) => {
  await context.route(url => url.origin !== baseURL, route => route.abort());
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

function fixtureWave() {
  const pcmLength = 16000 * 8;
  const wave = Buffer.alloc(44 + pcmLength);
  wave.write('RIFF', 0);
  wave.writeUInt32LE(wave.length - 8, 4);
  wave.write('WAVEfmt ', 8);
  wave.writeUInt32LE(16, 16);
  wave.writeUInt16LE(1, 20);
  wave.writeUInt16LE(1, 22);
  wave.writeUInt32LE(8000, 24);
  wave.writeUInt32LE(16000, 28);
  wave.writeUInt16LE(2, 32);
  wave.writeUInt16LE(16, 34);
  wave.write('data', 36);
  wave.writeUInt32LE(pcmLength, 40);
  return wave;
}

async function selectPassage(locator, text) {
  await locator.evaluate((paragraph, passage) => {
    const start = paragraph.textContent.indexOf(passage);
    if (start < 0) throw new Error('The selected passage is missing');
    const end = start + passage.length;
    const range = new Range();
    const walk = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT);
    let index = 0;
    let foundStart = false;
    while (walk.nextNode()) {
      const node = walk.currentNode;
      const next = index + node.length;
      if (!foundStart && start < next) {
        range.setStart(node, start - index);
        foundStart = true;
      }
      if (foundStart && end <= next) {
        range.setEnd(node, end - index);
        break;
      }
      index = next;
    }
    const selected = getSelection();
    selected.removeAllRanges();
    selected.addRange(range);
  }, text);
}

async function mockSpeech(page) {
  await page.addInitScript(() => {
    window.speechFixture = { text: '', cancels: 0 };
    Object.defineProperty(window, 'SpeechSynthesisUtterance', {
      configurable: true, value: class { constructor(text) { this.text = text; } },
    });
    Object.defineProperty(window, 'speechSynthesis', {
      configurable: true, value: {
        speak(utterance) { window.speechFixture.text = utterance.text; },
        cancel() { window.speechFixture.cancels++; },
      },
    });
  });
}

test('the browser policy blocks inline scripts while the sign-in page remains interactive', async ({ page }) => {
  const response = await page.goto('/login');
  expect(response.headers()['content-security-policy']).toContain("script-src 'self' 'wasm-unsafe-eval'");
  await expect(page.getByRole('button', { name: /^sign in$/i })).toBeVisible();
  await page.evaluate(() => {
    window.axiomInlineFixture = false;
    window.axiomBlockedInline = false;
    document.addEventListener('securitypolicyviolation', event => {
      if (event.blockedURI === 'inline' && event.effectiveDirective.startsWith('script-src')) {
        window.axiomBlockedInline = true;
      }
    });
    const script = document.createElement('script');
    script.textContent = 'window.axiomInlineFixture = true;';
    document.body.append(script);
  });
  await expect.poll(() => page.evaluate(() => window.axiomBlockedInline)).toBe(true);
  expect(await page.evaluate(() => window.axiomInlineFixture)).toBe(false);
});

test('Text reader keeps highlights, notes, and summaries when reopened and navigates to generated chapters', async ({ page, browserName }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await mockSpeech(page);
  const headers = await register(page);
  const sid = await createSession(page, headers, 'Solving equations', 'text');
  const source = [
    '# Linear equations',
    'An equation balances both sides.',
    'The first Repeat phrase belongs here.',
    'The second Repeat **phrase** belongs here.',
    'Legacy example with a single occurrence.',
    '<img src=x> is part of this study material.',
    ...Array.from({ length: 22 }, (_, index) => 'Work through practice example ' + (index + 1) + ' before checking your solution.'),
    'Check the solution by substituting the value into the original equation.',
  ].join('\n\n');
  const upload = await page.request.post('/api/session/' + sid + '/upload_doc', {
    headers, multipart: { file: { name: 'equations.txt', mimeType: 'text/plain', buffer: Buffer.from(source) } },
  });
  await expect(upload).toBeOK();
  await page.evaluate(id => sessionStorage.setItem('ann_' + id, JSON.stringify([
    { id: 7, text: 'Legacy example', color: 'yellow' },
  ])), sid);
  await page.goto('/session/' + sid);
  const reader = page.locator('#reader-body');
  await expect(reader.getByRole('heading', { name: 'Linear equations' })).toBeVisible();
  await expect(reader.locator('mark[data-ann-id="7"]')).toHaveText('Legacy example');
  await expect(reader.locator('img')).toHaveCount(0);
  await expect(reader.getByText('<img src=x> is part of this study material.')).toBeVisible();
  await page.getByRole('button', { name: 'Listen' }).click();
  await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible();
  expect(await page.evaluate(() => window.speechFixture.text)).toContain('An equation balances both sides.');
  await page.getByRole('button', { name: 'Pause' }).click();
  expect(await page.evaluate(() => window.speechFixture.cancels)).toBe(1);

  const passage = reader.getByText('An equation balances both sides.');
  await reader.focus();
  await selectPassage(passage, 'An equation balances both sides.');
  const explainButton = page.getByRole('button', { name: 'Explain', exact: true });
  await expect(explainButton).toBeVisible();
  await page.keyboard.press(browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab');
  await expect(explainButton).toBeFocused();
  const explain = page.waitForResponse(response => response.url().endsWith('/text_explain'));
  await page.keyboard.press('Enter');
  expect((await explain).request().postDataJSON()).toEqual({ text: 'An equation balances both sides.' });
  await expect(page.locator('#explain-text strong')).toHaveText('inverse operations');
  expect((await page.getByRole('region', { name: 'Explanation' }).boundingBox()).width).toBe(390);
  await page.getByRole('button', { name: 'Close explanation' }).click();
  await selectPassage(passage, 'An equation balances both sides.');
  await page.getByRole('button', { name: 'Add to notes' }).click();
  const notes = page.getByRole('textbox', { name: 'Study notes' });
  await expect(notes).toHaveValue('> An equation balances both sides.');
  await page.getByRole('button', { name: 'Preview', exact: true }).click();
  await expect(page.locator('#notes-preview blockquote')).toHaveText('An equation balances both sides.');
  await page.getByRole('button', { name: 'Save Notes' }).click();
  await expect(page.locator('#toast')).toHaveText('Notes saved');

  const second = reader.locator('p').filter({ hasText: 'The second Repeat phrase belongs here.' });
  await selectPassage(second, 'Repeat phrase');
  await page.getByRole('button', { name: 'Blue', exact: true }).click();
  const drawer = page.getByRole('region', { name: 'Annotations' });
  await expect(drawer.getByText('2 annotations')).toBeVisible();
  await expect(second.locator('mark[data-color="blue"]')).toHaveText(['Repeat ', 'phrase']);
  await page.getByRole('button', { name: 'Close annotations' }).click();
  await page.getByRole('tab', { name: 'Notes' }).press('Home');
  await expect(page.getByRole('tab', { name: 'Learn' })).toHaveAttribute('aria-selected', 'true');
  await page.getByRole('button', { name: 'Chapters AI sections' }).click();
  await page.getByRole('button', { name: 'Split into Chapters' }).click();
  await page.getByRole('button', { name: /Check the solution/ }).click();
  await expect(reader.getByText('Check the solution by substituting the value into the original equation.')).toBeInViewport();

  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Summary Key points' }).click();
  await page.getByRole('button', { name: 'Generate Summary' }).click();
  await expect(page.locator('#summary-output strong')).toHaveText('equal');
  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Quiz Test yourself' }).click();
  await page.getByRole('button', { name: 'Medium' }).click();
  await page.getByRole('button', { name: '10 Qs' }).click();
  const quiz = page.waitForResponse(response => response.url().endsWith('/quiz'));
  await page.getByRole('button', { name: 'Generate Quiz' }).click();
  expect((await quiz).request().postDataJSON()).toEqual({ difficulty: 'intermediate', num_questions: 10 });
  await page.getByRole('button', { name: 'B. Multiplication' }).click();
  await expect(page.getByRole('button', { name: 'B. Multiplication' })).toHaveClass(/wrong/);
  await expect(page.getByRole('button', { name: 'A. Subtraction' })).toHaveClass(/correct/);

  await page.goto('/history');
  await page.getByRole('link', { name: /Solving equations/ }).click();
  await expect(second.locator('mark')).toHaveCount(2);
  await expect(reader.locator('p').filter({ hasText: 'The first Repeat phrase' }).locator('mark')).toHaveCount(0);
  await page.getByRole('button', { name: 'Annotations', exact: true }).click();
  await drawer.getByRole('button', { name: 'Repeat phrase', exact: true }).click();
  await expect(second.locator('mark').first()).toHaveClass('ann-pulse');
  await drawer.locator('.ann-card').filter({ hasText: 'Repeat phrase' }).getByRole('button', { name: 'Remove highlight' }).click();
  await expect(second.locator('mark')).toHaveCount(0);
  expect(await page.evaluate(id => JSON.parse(sessionStorage.getItem('ann_' + id)).length, sid)).toBe(1);
  await page.getByRole('button', { name: 'Close annotations' }).click();
  await page.getByRole('button', { name: 'Notes Your thoughts' }).click();
  await expect(notes).toHaveValue('> An equation balances both sides.');
  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Summary Key points' }).click();
  await expect(page.getByRole('button', { name: 'Regenerate Summary' })).toBeVisible();
  await expect(page.locator('#summary-output strong')).toHaveText('equal');
});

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
  await search.fill('  ALGEBRA  ');
  await expect(cards).toHaveText(['Algebra notes', 'Algebra lecture']);
  await page.getByRole('button', { name: 'PDF', exact: true }).click();
  await expect(cards).toHaveText(['Algebra notes']);
  await search.fill('private');
  await expect(page.getByText('No spaces match your search.')).toBeVisible();
  await expect(page.locator('#stat-total')).toHaveText('6');

  await search.clear();
  await expect(cards).toHaveText(['Algebra notes']);
  await page.getByRole('button', { name: 'All', exact: true }).click();
  const chat = page.getByRole('link', { name: /Revision/ });
  await chat.focus();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(`/chat/${ids[0]}`);
  await page.goBack();
  await expect(cards).toHaveText(sessions.toReversed().map(([title]) => title));
  for (const index of [1, 2]) {
    await page.getByRole('link', { name: new RegExp(sessions[index][0]) }).click();
    await expect(page).toHaveURL(`/session/${ids[index]}`);
    await page.goBack();
  }
});

test('History redirects anonymous visitors and links an empty library to the dashboard', async ({ page }) => {
  await page.goto('/history');
  await expect(page).toHaveURL('/login');
  await register(page);
  await expect(page.getByRole('heading', { name: 'No spaces yet' })).toBeVisible();
  for (const id of ['total', 'yt', 'other']) await expect(page.locator(`#stat-${id}`)).toHaveText('0');
  await page.getByRole('link', { name: 'Create your first space' }).click();
  await expect(page).toHaveURL('/dashboard');
});

test('History supports mobile navigation and confirms permanent deletion', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const headers = await register(page);
  const title = '</script><p>Long study title ' + 'Geometry'.repeat(12);
  const sid = await createSession(page, headers, title, 'topic');
  await page.goto('/history');

  const heading = page.getByRole('heading', { name: 'Study History' });
  await expect(heading).toBeVisible();
  await expect(page.locator('.s-topic')).toHaveText(title);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  const card = page.getByRole('link', { name: /Long study title/ });
  await expect(card).toHaveCSS('transition-duration', '0s');
  const nav = page.getByRole('navigation', { name: 'Axiom' });
  await expect(nav.getByRole('link', { name: 'Profile' })).toHaveAttribute('href', '/profile');
  await expect(nav.getByRole('link', { name: 'Home' })).toHaveAttribute('href', '/');
  await expect(nav.getByRole('link', { name: 'Dashboard' })).toHaveAttribute('href', '/dashboard');
  await expect(page.getByRole('link', { name: 'New space' })).toHaveAttribute('href', '/dashboard');

  const open = page.getByRole('button', { name: /Delete .*Long study title/ });
  await open.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Delete this space?' });
  await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(open).toBeFocused();
  await expect(card).toBeVisible();

  const endpoint = `/api/session/${sid}/delete`;
  await page.route(endpoint, route => route.fulfill({ status: 503, json: { ok: false } }));
  await open.click();
  const confirm = dialog.getByRole('button', { name: 'Delete space' });
  await confirm.click();
  await expect(dialog.getByRole('alert')).toHaveText('Could not delete this space. Try again.');
  await expect(page.locator('#stat-total')).toHaveText('1');
  await page.unroute(endpoint);

  const deleted = page.waitForResponse(response => response.url().endsWith(endpoint));
  await confirm.click();
  const result = await deleted;
  expect(result.status()).toBe(200);
  expect(result.request().method()).toBe('DELETE');
  expect(await result.request().headerValue('X-CSRF-Token')).toBe(headers['X-CSRF-Token']);
  await expect(dialog).toBeHidden();
  await expect(heading).toBeFocused();
  await expect(page.getByRole('status')).toContainText('Deleted');
  await expect(page.getByRole('heading', { name: 'No spaces yet' })).toBeVisible();
  await expect(page.locator('#stat-total')).toHaveText('0');
  expect((await page.request.get(`/session/${sid}`)).status()).toBe(404);
  await page.reload();
  await expect(page.getByRole('heading', { name: 'No spaces yet' })).toBeVisible();
  await nav.getByRole('button', { name: 'Sign out' }).click();
  await expect(page).toHaveURL('/');
  await page.goto('/history');
  await expect(page).toHaveURL('/login');
  expect(errors).toEqual([]);
});

test('One learner creates, studies, and reopens all six modes through Dashboard and History', async ({ page }) => {
  test.setTimeout(60_000);
  await register(page);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const pdf = await page.request.get('/_fixtures/lecture.pdf');
  await expect(pdf).toBeOK();
  const fixtures = [
    { mode: 'topic', source: 'Study a topic', title: 'Revision geometry' },
    { mode: 'text', source: 'Paste text', title: 'Revision handout', content: 'Rearrange the equation to isolate the variable.' },
    { mode: 'pdf', source: 'Upload file', title: 'Revision workbook',
      file: { name: 'workbook.pdf', mimeType: 'application/pdf', buffer: await pdf.body() } },
    { mode: 'audio', source: 'Audio', title: 'Revision recording',
      file: { name: 'recording.wav', mimeType: 'audio/wav', buffer: fixtureWave() } },
    { mode: 'youtube', source: 'YouTube', title: 'Fixture lecture' },
  ];
  const savedSpaces = [];

  function openTool(mode, name) {
    return mode === 'topic' || mode === 'youtube' ?
      page.getByRole('tab', { name, exact: true }).click() :
      page.getByRole('button', { name: new RegExp('^' + name + ' ') }).click();
  }

  for (const fixture of fixtures) {
    const { mode, source, title, file, content } = fixture;
    await test.step('Create and save ' + mode, async () => {
      await page.goto('/dashboard');
      await page.getByRole('button', { name: source, exact: true }).click();
      const dialog = page.getByRole('dialog', { name: source });
      if (file) await dialog.getByLabel(mode === 'audio' ? 'Audio file' : 'Document file').setInputFiles(file);
      if (content) await dialog.getByLabel('Content', { exact: true }).fill(content);
      if (mode === 'youtube') await dialog.getByLabel('YouTube URL').fill('https://youtu.be/dQw4w9WgXcQ');
      else await dialog.getByLabel(mode === 'topic' ? 'Topic' : 'Title', { exact: true }).fill(title);
      await dialog.getByRole('button', { name: mode === 'audio' ? 'Transcribe & study' : 'Start learning' }).click();
      await expect(page).toHaveURL(/\/session\/[\w-]+$/);

      // The published transcript is ready when the YouTube route opens.
      if (mode === 'youtube') {
        await expect(page.locator('#transcript-list')).toContainText('An equation balances both sides.');
      }
      await openTool(mode, 'Summary');
      await page.getByRole('button', { name: 'Generate Summary' }).click();
      await expect(page.locator('#summary-content strong, #summary-output strong')).toHaveText('equal');
      if (mode !== 'topic' && mode !== 'youtube') await page.getByRole('tab', { name: 'Learn' }).click();
      await openTool(mode, 'Notes');
      const note = 'Saved for ' + title;
      await page.getByRole('textbox', { name: 'Study notes' }).fill(note);
      const save = page.waitForResponse(response => response.url().endsWith('/save_notes'));
      await page.getByRole('button', { name: 'Save Notes', exact: true }).click();
      expect((await save).ok()).toBe(true);
      savedSpaces.push({ ...fixture, path: new URL(page.url()).pathname, note });
    });
  }

  const question = 'How do I check the solution to an equation?';
  await page.goto('/dashboard');
  await page.getByLabel('Ask Axiom').fill(question);
  await page.getByLabel('Ask Axiom').press('Enter');
  await expect(page).toHaveURL(/\/chat\/[\w-]+$/);
  await expect(page.getByText('inverse operations', { exact: true })).toBeVisible();
  const chat = new URL(page.url()).pathname;
  const history = page.locator('#history-root');
  await page.goto('/history');
  await expect(history.locator('#stat-total')).toHaveText('6');
  const titles = [...fixtures.map(({ title }) => title), question].reverse();
  await expect(history.locator('.s-topic')).toHaveText(titles);
  await history.getByRole('link', { name: new RegExp(question.slice(0, -1)) }).click();
  await expect(page).toHaveURL(chat);
  await expect(page.getByText(question, { exact: true }).last()).toBeVisible();
  await expect(page.getByText('inverse operations', { exact: true })).toBeVisible();

  for (const { mode, title, path, content, note } of savedSpaces) {
    await test.step('Reopen ' + mode, async () => {
      await page.goto('/history');
      await history.locator('a[href="' + path + '"]').filter({ hasText: title }).click();
      await expect(page).toHaveURL(path);
      if (mode === 'text') await expect(page.locator('#reader-body')).toContainText(content);
      if (mode === 'pdf') await expect(page.locator('#total-pages')).toHaveText('2');
      if (mode === 'audio') {
        await expect(page.locator('#session-audio')).toBeAttached();
        await expect(page.locator('#reader-body')).toContainText('Sound waves travel through a medium.');
      }
      if (mode === 'youtube') await expect(page.locator('#transcript-list')).toContainText('An equation balances both sides.');
      await openTool(mode, 'Summary');
      await expect(page.locator('#summary-content strong, #summary-output strong')).toHaveText('equal');
      if (mode !== 'topic' && mode !== 'youtube') await page.getByRole('tab', { name: 'Learn' }).click();
      await openTool(mode, 'Notes');
      await expect(page.getByRole('textbox', { name: 'Study notes' })).toHaveValue(note);
    });
  }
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
  const workerPolicy = page.waitForResponse(response => response.url().endsWith('/legacy/build/pdf.worker.min.mjs'));
  await page.getByRole('link', { name: /Browser fixture PDF/ }).click();
  await expect(page.locator('#total-pages')).toHaveText('2');
  expect((await workerPolicy).headers()['content-security-policy']).toContain("connect-src 'self'");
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
  const position = await first.locator('.pdf-highlight').first().getAttribute('style');
  await page.getByTitle('Zoom in').click();
  await expect(page.locator('#zoom-label')).toHaveText('117%');
  await expect(first.locator('.pdf-highlight')).toBeVisible();
  await expect(first.locator('.pdf-highlight').first()).toHaveAttribute('style', position);
  await page.reload();
  await expect(first.locator('.pdf-highlight')).toBeVisible();

  await page.getByTitle('Next', { exact: true }).click();
  await expect(page.locator('#current-page')).toHaveText('2');
  const rotated = page.locator('#pdf-page-2 .pdf-text-layer[data-main-rotation="90"]');
  await expect(rotated.getByText('Fixture rotated page')).toBeVisible();
  await page.locator('#vt-ocr').click();
  await expect(page.locator('#ocr-view')).toContainText('Fixture first page');

  await context.route('**/static/frontend/pdfjs/*/legacy/build/pdf.min.mjs', route => route.abort());
  await page.reload();
  await page.getByRole('button', { name: 'View OCR output instead' }).click();
  await expect(page.locator('#ocr-view')).toContainText('Fixture first page');
  expect(errors).toEqual([]);
});

test('Scanned PDF reopens OCR highlights, notes, and chat and supports chapters and figures on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await mockSpeech(page);
  const headers = await register(page);
  const sid = await createSession(page, headers, 'Scan exercises', 'pdf');
  const api = '/api/session/' + sid;
  const scan = await page.request.get('/_fixtures/scanned.pdf');
  await expect(scan).toBeOK();
  const upload = await page.request.post(api + '/upload_doc', {
    headers: { ...headers, Prefer: 'respond-async' },
    multipart: { file: { name: 'scan.pdf', mimeType: 'application/pdf', buffer: await scan.body() } },
  });
  expect(upload.status()).toBe(202);
  const { job_id: jobId } = await upload.json();
  await expect.poll(async () => {
    const response = await page.request.get(`${api}/ingestion/${jobId}`);
    return (await response.json()).status;
  }).toBe('succeeded');
  const original = await page.request.post(api + '/annotations', {
    headers, data: { annotations: [{ id: 7, text: 'Legacy scan', page: 0, rects: [], color: 'yellow' }] },
  });
  await expect(original).toBeOK();

  await page.goto('/session/' + sid);
  await expect(page.locator('#pdf-page-1 canvas')).toBeInViewport();
  await expect(page.locator('#pdf-page-1 .pdf-text-layer span')).toHaveCount(0);
  await expect(page.locator('#pdf-container')).toBeInViewport();
  await page.getByRole('button', { name: 'Listen', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Pause', exact: true })).toBeVisible();
  expect(await page.evaluate(() => window.speechFixture.text)).toContain('Legacy scan content.');
  await page.getByRole('button', { name: 'Pause', exact: true }).click();
  const ocr = page.locator('#ocr-view');
  await expect(ocr.locator('mark[data-ann-id="7"]')).toHaveText('Legacy scan');

  const second = ocr.locator('p').filter({ hasText: 'Second Repeat phrase belongs here.' });
  await second.scrollIntoViewIfNeeded();
  await selectPassage(second, 'Repeat phrase');
  await page.route('**/annotations', async route => {
    if (route.request().method() === 'POST') await route.fulfill({ status: 502, json: { ok: false } });
    else await route.continue();
  });
  await page.getByRole('button', { name: 'Red', exact: true }).click();
  await expect(second.locator('mark[data-color="red"]')).toHaveCount(2);
  const retry = page.getByRole('button', { name: 'Retry saving highlights' });
  await expect(retry).toBeVisible();
  await page.unroute('**/annotations');
  const saved = page.waitForResponse(response => response.url().endsWith('/annotations') && response.request().method() === 'POST');
  await retry.click();
  const receipt = await saved;
  expect(receipt.ok()).toBe(true);
  const annotations = receipt.request().postDataJSON().annotations;
  expect(annotations.at(-1)).toMatchObject({ page: 0, ocr: { quote: 'Repeat phrase' } });
  await page.getByRole('button', { name: 'Close annotations' }).click();

  const passage = ocr.getByText('Legacy scan content.', { exact: true });
  await passage.scrollIntoViewIfNeeded();
  await selectPassage(passage, 'Legacy scan content.');
  await page.getByRole('button', { name: 'Explain', exact: true }).click();
  await expect(page.locator('#explain-text strong')).toHaveText('inverse operations');
  await page.getByRole('button', { name: 'Close explanation' }).click();
  await selectPassage(passage, 'Legacy scan content.');
  await page.getByRole('button', { name: 'Add to notes', exact: true }).click();
  await expect(page.getByRole('textbox', { name: 'Study notes' })).toHaveValue('> Legacy scan content.');
  await page.getByRole('button', { name: 'Save Notes' }).click();
  await expect(page.locator('#toast')).toHaveText('Notes saved');
  await selectPassage(passage, 'Legacy scan content.');
  await page.getByRole('button', { name: 'Chat', exact: true }).click();
  const composer = page.getByRole('textbox', { name: 'Ask about this document' });
  await expect(composer).toHaveValue('Explain this: "Legacy scan content."');
  await composer.press('Enter');
  await expect(page.locator('#chat-messages strong')).toHaveText('inverse operations');

  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Chapters AI sections' }).click();
  await page.getByRole('button', { name: 'Split into Chapters' }).click();
  await page.getByRole('button', { name: /Check the solution/ }).click();
  await expect(ocr.getByText('Check the solution by substituting the value into the original equation.')).toBeInViewport();
  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Figures Extracted images' }).click();
  await page.getByRole('button', { name: 'Figure 1 (Page 1)' }).click();
  const lightbox = page.getByRole('dialog', { name: 'Figure 1' });
  await expect(lightbox).toBeVisible();
  await expect.poll(() => lightbox.locator('img').evaluate(image => image.naturalWidth)).toBe(1);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Figure 1' })).toHaveCount(0);
  const download = page.waitForEvent('download');
  await page.getByRole('link', { name: 'Save', exact: true }).click();
  expect((await download).suggestedFilename()).toBe('figure_p1_1.png');

  await page.getByRole('button', { name: 'New Exam' }).click();
  await expect(page.getByText("Timed test generated from this PDF's content.")).toBeVisible();
  await page.getByRole('button', { name: 'Start Exam' }).click();
  await page.getByRole('button', { name: 'A. Subtraction' }).click();
  await page.getByRole('button', { name: 'Finish exam', exact: true }).click();
  await expect(page.locator('.results-score')).toHaveText('50%');
  await page.getByRole('button', { name: 'Close', exact: true }).click();
  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Summary Key points' }).click();
  await page.getByRole('button', { name: 'Generate Summary' }).click();
  await expect(page.locator('#summary-output strong')).toHaveText('equal');

  await page.goto('/history');
  await page.getByRole('link', { name: /Scan exercises/ }).click();
  await page.getByRole('tab', { name: 'Chat', exact: true }).click();
  await expect(page.locator('#chat-messages strong')).toHaveText('inverse operations');
  await page.getByRole('button', { name: 'Annotations', exact: true }).click();
  const drawer = page.getByRole('region', { name: 'Annotations' });
  await drawer.getByRole('button', { name: 'Repeat phrase', exact: true }).click();
  await expect(page.getByRole('button', { name: 'OCR', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(second.locator('mark')).toHaveCount(2);
  await expect(ocr.locator('p').filter({ hasText: 'First Repeat phrase' }).locator('mark')).toHaveCount(0);
  const removed = page.waitForResponse(response => response.url().endsWith('/annotations') && response.request().method() === 'POST');
  await drawer.locator('.ann-card').filter({ hasText: 'Repeat phrase' }).getByRole('button', { name: 'Remove highlight' }).click();
  expect((await removed).ok()).toBe(true);
  await expect(second.locator('mark')).toHaveCount(0);
  await page.getByRole('button', { name: 'Close annotations' }).click();
  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Notes Your thoughts' }).click();
  await expect(page.getByRole('textbox', { name: 'Study notes' })).toHaveValue('> Legacy scan content.');
  await page.getByRole('tab', { name: 'Learn' }).click();
  await page.getByRole('button', { name: 'Summary Key points' }).click();
  await expect(page.locator('#summary-output strong')).toHaveText('equal');
});

test('Audio and YouTube material reopen with the player, transcript, and saved summary', async ({ page }) => {
  const headers = await register(page);
  const videoSid = await createSession(page, headers, 'Equations lecture', 'youtube');
  await page.goto('/dashboard');
  await page.getByRole('button', {name: 'Audio', exact: true}).click();
  await page.getByLabel('Audio file').setInputFiles({ name: 'lecture.wav', mimeType: 'audio/wav', buffer: fixtureWave() });
  await page.getByLabel('Title', {exact: true}).fill('Sound waves');
  const receipt = page.waitForResponse(response => response.url().endsWith('/upload_audio'));
  await page.getByRole('button', {name: 'Transcribe & study'}).click();
  const audio = await receipt;
  expect(audio.status()).toBe(202);
  await expect(page.locator('#session-audio')).toBeAttached();
  const audioUrl = await page.locator('#session-audio').getAttribute('src');
  const video = await page.request.post(`/api/session/${videoSid}/add_youtube`, {
    headers, data: { url: 'https://youtu.be/dQw4w9WgXcQ' },
  });
  await expect(video).toBeOK();

  await page.goto('/history');
  await page.getByRole('link', { name: /Sound waves/ }).click();
  const audioPlayer = page.locator('#session-audio');
  await expect(audioPlayer).toHaveAttribute('src', audioUrl);
  await expect(page.getByText('Sound waves travel through a medium.')).toBeVisible();
  const seek = page.getByRole('slider', { name: 'Seek audio' });
  await expect(seek).toBeEnabled();
  await seek.fill('3');
  await expect(page.locator('.ap-time')).toHaveText('0:03 / 0:08');
  await page.getByRole('button', { name: 'Mute', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Unmute' })).toBeVisible();
  await page.getByRole('button', { name: 'Play', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Pause', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Notes Your thoughts' }).click();
  expect(await audioPlayer.evaluate(audio => !audio.paused && audio.muted && audio.currentTime >= 3)).toBe(true);
  await page.getByRole('button', { name: 'Pause', exact: true }).click();
  await expect.poll(() => audioPlayer.evaluate(audio => audio.paused)).toBe(true);
  await page.getByRole('button', { name: 'New Exam' }).click();
  await expect(page.getByText('Timed test generated from the audio lecture transcript.')).toBeVisible();
  await page.getByRole('button', { name: 'Start Exam' }).click();
  await page.getByRole('button', { name: 'A. Subtraction' }).click();
  await page.getByRole('button', { name: 'Next', exact: true }).click();
  await page.getByRole('button', { name: 'B. 4', exact: true }).click();
  await page.getByRole('button', { name: 'Finish', exact: true }).click();
  await expect(page.locator('.results-detail')).toHaveText('Excellent!');
  await page.getByRole('button', { name: 'Close', exact: true }).click();
  await audioPlayer.evaluate(audio => audio.dispatchEvent(new Event('error')));
  await expect(page.getByRole('link', { name: 'Download audio' })).toHaveAttribute('href', new RegExp(`${audioUrl}$`));
  const media = await page.request.get(audioUrl, { headers: { Range: 'bytes=0-3' } });
  expect(media.status()).toBe(206);
  expect((await media.body()).toString()).toBe('RIFF');

  await page.goto('/history');
  await page.getByRole('link', { name: /Equations lecture|Fixture lecture/ }).click();
  await expect(page.locator('#transcript-list')).toContainText('An equation balances both sides.');
  const summary = page.locator('[data-tab="summary"]');
  await summary.click();
  await page.getByRole('button', { name: 'Generate Summary' }).click();
  await expect(page.locator('#summary-content strong')).toHaveText('equal');
  await page.reload();
  await summary.click();
  await expect(page.locator('#transcript-list')).toContainText('An equation balances both sides.');
  await expect(page.locator('#summary-content strong')).toHaveText('equal');
});

test('A YouTube link shows dashboard progress until extraction succeeds', async ({ page }) => {
  await register(page);
  await page.goto('/dashboard');
  const id = 'Rl0ludWTLxs';
  let polls = 0;
  let release;
  const extraction = new Promise(resolve => { release = resolve; });
  await page.route(/\/api\/session\/[^/]+\/ingestion\/[^/]+$/, async route => {
    polls += 1;
    if (polls < 3) {
      await route.fulfill({ json: { ok: true, status: polls === 1 ? 'queued' : 'running', attempts: polls - 1 } });
      return;
    }
    await extraction;
    await route.continue();
  });
  await page.route('https://www.youtube.com/embed/**', route => route.fulfill({
    contentType: 'text/html', body: '<p>Player fixture</p>',
  }));
  await page.getByRole('button', { name: 'YouTube', exact: true }).click();
  await page.getByLabel('YouTube URL').fill('https://youtu.be/' + id);
  await page.getByRole('button', { name: 'Start learning' }).click();
  const toast = page.getByRole('complementary', { name: 'YouTube import' });
  try {
    await expect(toast.getByRole('status')).toHaveText('YouTube import queued…');
    await expect(toast.getByRole('status')).toHaveText('Extracting the YouTube transcript…');
    await expect(page).toHaveURL('/dashboard');
    await expect(page.locator('#yt-iframe')).toHaveCount(0);
    const bounds = await toast.boundingBox();
    expect(bounds.y + bounds.height).toBeCloseTo(page.viewportSize().height - 16, 0);
  } finally {
    release();
  }
  await expect(page).toHaveURL(/\/session\/[\w-]+$/);
  await expect(page.locator('#transcript-list')).toContainText('An equation balances both sides.');
  const iframe = page.locator('#yt-iframe');
  const src = new URL(await iframe.getAttribute('src'));
  expect(src.pathname).toBe('/embed/' + id);
  expect(src.searchParams.get('origin')).toBe(new URL(page.url()).origin);
  await expect(page.frameLocator('#yt-iframe').getByText('Player fixture')).toBeVisible();
});

test('A quota-limited YouTube import can retry on Dashboard in the same session', async ({ page }) => {
  await register(page);
  await page.goto('/dashboard');
  await page.getByRole('button', {name: 'YouTube'}).click();
  await page.getByLabel('YouTube URL').fill('https://youtu.be/fixtureYT02');
  const receipt = page.waitForResponse(response => response.url().endsWith('/add_youtube'));
  await page.getByRole('button', {name: 'Start learning'}).click();
  const queued = await receipt;
  expect(queued.status()).toBe(202);
  const sid = new URL(queued.url()).pathname.split('/')[3];
  const toast = page.getByRole('complementary', { name: 'YouTube import' });
  await expect(toast.getByRole('status')).toContainText('quota');
  await expect(page).toHaveURL('/dashboard');

  await toast.getByLabel('Supadata API key').fill('browser-fixture-key');
  const retry = page.waitForResponse(response => response.url().endsWith('/retry'));
  await toast.getByRole('button', { name: 'Save key and retry' }).click();
  expect((await retry).status()).toBe(202);
  await expect(page.locator('#transcript-list')).toContainText('An equation balances both sides.');
  await expect(page).toHaveURL(new RegExp(`/session/${sid}$`));
  expect((await (await page.request.get('/api/user/stats')).json()).total_sessions).toBe(1);
});

test('A failed YouTube import can still resume from History', async ({ page }) => {
  const headers = await register(page);
  const sid = await createSession(page, headers, 'YouTube recovery', 'youtube');
  const path = '/api/session/' + sid;
  const submit = await page.request.post(path + '/add_youtube', {
    headers, data: { url: 'https://youtu.be/fixtureYT02' },
  });
  expect(submit.status()).toBe(202);
  await page.goto('/history');
  await page.getByRole('link', { name: /YouTube recovery/ }).click();
  await page.getByLabel('Supadata API key').fill('browser-fixture-key');
  const retry = page.waitForResponse(response => response.url().endsWith('/retry'));
  await page.getByRole('button', { name: 'Save key and retry' }).click();
  expect((await retry).status()).toBe(202);
  await expect(page.locator('#transcript-list')).toContainText('An equation balances both sides.');
  await expect(page).toHaveURL('/session/' + sid);
});

test('Dashboard creates a topic, reopens it and deletes it with confirmation', async ({ page }) => {
  await register(page);
  await page.goto('/dashboard');
  const saved = page.waitForResponse(response => response.url().endsWith('/api/user/model'));
  const picker = page.getByLabel('Tutor model');
  await picker.selectOption('groq_gpt_oss');
  expect((await saved).status()).toBe(200);
  await page.getByRole('button', { name: 'Dark theme' }).click();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Light theme' })).toBeVisible();
  await expect(picker).toHaveValue('groq_gpt_oss');
  await page.getByRole('button', { name: 'Study a topic' }).click();
  await page.getByLabel('Topic', { exact: true }).fill('Wave theory');
  await page.getByLabel('Category').selectOption('Science');
  await page.getByLabel('Level').selectOption('advanced');
  await page.getByLabel('Learning goal').fill('Prepare for finals');
  await page.getByRole('button', { name: 'Start learning' }).click();
  await expect(page).toHaveURL(/\/session\//);
  const path = new URL(page.url()).pathname;
  expect(await (await page.request.get('/api' + path + '/data')).json()).toMatchObject({
    topic: 'Wave theory', category: 'Science', knowledge_level: 'advanced', learning_goal: 'Prepare for finals',
  });
  await page.goto('/dashboard');
  await expect(page.getByRole('link', { name: /Wave theory/ })).toHaveAttribute('href', path);
  await page.getByRole('button', { name: 'List view' }).click();
  await page.reload();
  await expect(page.getByRole('button', { name: 'List view' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'Grid view' }).click();
  const actions = page.getByRole('button', { name: 'Actions for Wave theory' });
  await actions.press('Enter');
  await expect(page.getByRole('menuitem', { name: 'Open space' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(actions).toBeFocused();
  await actions.click();
  await page.getByRole('menuitem', { name: 'Delete', exact: true }).click();
  await page.getByRole('button', { name: 'Delete space' }).click();
  await expect(page.getByRole('heading', { name: 'Try a question' })).toBeVisible();
  await page.getByRole('button', { name: 'Explain how ocean tides work' }).click();
  await expect(page.getByLabel('Ask Axiom')).toHaveValue('Explain how ocean tides work');
  await expect(page.getByLabel('Ask Axiom')).toBeFocused();
  expect((await page.request.get(path)).status()).toBe(404);
});

test('Dashboard validates sources and retries a failed text upload in one space', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await register(page);
  await page.goto('/dashboard');
  await page.getByRole('button', { name: 'YouTube' }).click();
  await page.getByLabel('YouTube URL').fill('https://example.test/bad-video');
  const start = page.getByRole('button', { name: 'Start learning' });
  await start.click();
  await expect(page.getByRole('alert')).toContainText('valid YouTube');
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Audio', exact: true }).click();
  await page.getByRole('button', { name: 'Record voice' }).click();
  await page.evaluate(() => Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: async () => { throw new Error('Denied'); } },
  }));
  await page.getByRole('button', { name: 'Start recording' }).click();
  await expect(page.getByRole('alert')).toContainText('Microphone unavailable');
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Paste text' }).click();
  await page.getByLabel('Content', { exact: true }).fill('The speed of sound varies by medium.');
  await page.route('**/upload_doc', route => route.fulfill({ status: 503, json: { error: 'Try again' } }), { times: 1 });
  await start.click();
  await expect(page.getByRole('alert')).toContainText('Try again');
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  await start.click();
  await expect(page).toHaveURL(/\/session\//);
  await expect(page.getByText('The speed of sound varies by medium.').first()).toBeVisible();
  expect((await (await page.request.get('/api/user/stats')).json()).total_sessions).toBe(1);
});

test('Dashboard opens a PDF and sends the first chat question only once', async ({ page }) => {
  await register(page);
  await page.goto('/dashboard');
  const fixture = await page.request.get('/_fixtures/lecture.pdf');
  await page.getByRole('button', { name: 'Upload file' }).click();
  await page.getByLabel('Document file').setInputFiles({
    name: 'lesson.pdf', mimeType: 'application/pdf', buffer: await fixture.body(),
  });
  await page.getByRole('button', { name: 'Start learning' }).click();
  await expect(page.locator('#total-pages')).toHaveText('2');
  await page.goto('/dashboard');
  const questions = [];
  await page.route('**/thread/*/chat', route => {
    questions.push(route.request().postDataJSON().message);
    return route.fulfill({ json: { ok: true, result: 'Fixture answer', result_html: '<p>Fixture answer</p>' } });
  });
  const composer = page.getByLabel('Ask Axiom');
  await composer.fill('What is x & y?');
  await composer.press('Enter');
  await expect(page.getByText('Fixture answer')).toBeVisible();
  await expect(page).toHaveURL(/\/chat\/[\w-]+$/);
  expect(questions).toEqual(['What is x & y?']);
  expect((await (await page.request.get('/api/user/stats')).json()).total_sessions).toBe(2);
});

test('Public pages preserve signed-out links and the landing demo', async ({ page }) => {
  await page.goto('/');
  const nav = page.locator('#navbar');
  await expect(nav.getByRole('link', { name: 'Log in' })).toHaveAttribute('href', '/login');
  await expect(nav.getByRole('link', { name: 'Get started' })).toHaveAttribute('href', '/register');
  await nav.getByRole('link', { name: 'How it works' }).click();
  await expect(page).toHaveURL(/#hiw$/);
  await expect(nav).toHaveClass(/scrolled/);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.reload();
  await expect(page.locator('#demo-reply')).toBeVisible();
  await expect(page.locator('[data-count="10000"]')).toHaveText('10K+');
  await page.goto('/about');
  await expect(page.getByRole('link', { name: 'Sign In', exact: true }).first()).toHaveAttribute('href', '/login');
  await page.goto('/profile');
  await expect(page).toHaveURL('/login');
});

test('Account forms preserve registration, profile editing, avatar recovery and sign-in', async ({ page }) => {
  const username = 'fixture-' + randomUUID();
  const password = 'Fixture-Pass5';
  const newPassword = 'New-Fixture-Pass5';
  await page.goto('/register');
  await expect(page.getByRole('link', { name: 'Continue with Google' })).toHaveAttribute('href', '/auth/google');
  await page.getByRole('button', { name: 'Create account' }).click();
  await expect(page.getByRole('alert')).toHaveText('Please fill in all required fields.');
  await page.getByLabel('Full name').fill('Fixture Learner');
  await page.getByLabel('Username', { exact: true }).fill(username);
  await page.getByLabel('Email', { exact: true }).fill(username + '@example.test');
  const passwordField = page.getByLabel('Create a password');
  await passwordField.fill(password);
  await expect(page.getByText('Very strong')).toBeVisible();
  await page.getByRole('button', { name: 'Show password' }).click();
  await expect(passwordField).toHaveAttribute('type', 'text');
  await page.getByRole('button', { name: 'Hide password' }).click();
  await expect(passwordField).toHaveAttribute('type', 'password');
  await passwordField.press('Enter');
  await expect(page).toHaveURL('/dashboard');
  await page.goto('/register');
  await expect(page).toHaveURL('/dashboard');
  await page.goto('/about');
  await expect(page.getByRole('navigation').getByRole('link', { name: 'Dashboard' })).toHaveAttribute('href', '/dashboard');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/profile');
  await expect(page.getByText('Fixture Learner', { exact: true }).last()).toBeVisible();
  await expect(page.getByLabel('Email address')).toBeDisabled();
  await page.getByLabel('Full Name').fill('Updated Learner');
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect(page.getByText('Profile updated successfully.')).toBeVisible();
  await expect(page.locator('.pb-name')).toHaveText('Updated Learner');
  await page.setViewportSize({ width: 1280, height: 850 });
  await expect(page.locator('.sidebar-user-name')).toHaveText('Updated Learner');
  await page.setViewportSize({ width: 390, height: 844 });

  const file = page.locator('#avatar-file-input');
  const avatar = page.locator('.pb-avatar img');
  const originalAvatar = await avatar.getAttribute('src');
  await file.setInputFiles({ name: 'fake.png', mimeType: 'image/png', buffer: Buffer.from('fake image') });
  await expect(page.getByRole('alert')).toContainText('do not match');
  await expect(avatar).toHaveAttribute('src', originalAvatar);
  const png = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGMAAQAABQABDQottAAAAABJRU5ErkJggg==', 'base64',
  );
  await file.setInputFiles({ name: 'fixture.png', mimeType: 'image/png', buffer: png });
  await expect(page.getByText('Photo updated ✓')).toBeVisible();
  await expect(avatar).toHaveAttribute('src', /^\/static\/avatars\/\w+\.png$/);
  const uploadedAvatar = await avatar.getAttribute('src');
  await expect(await page.request.get(uploadedAvatar)).toBeOK();

  const current = page.getByLabel('Current password');
  const next = page.getByLabel('New password', { exact: true });
  const confirmation = page.getByLabel('Confirm new password');
  await current.fill('invalid');
  await next.fill(newPassword);
  await confirmation.fill('does not match');
  const update = page.getByRole('button', { name: 'Update password' });
  await update.click();
  await expect(page.getByRole('alert')).toHaveText('New passwords do not match.');
  await confirmation.fill(newPassword);
  await update.click();
  await expect(page.getByRole('alert')).toHaveText('Current password incorrect');
  await current.fill(password);
  await update.click();
  await expect(page.getByText('Password updated successfully.')).toBeVisible();
  await expect(current).toHaveValue('');

  await page.setViewportSize({ width: 1280, height: 850 });
  await page.reload();
  await expect(page.getByLabel('Full Name')).toHaveValue('Updated Learner');
  await expect(avatar).toHaveAttribute('src', uploadedAvatar);
  await expect(page.locator('.profile-banner')).toBeInViewport();
  const sidebar = await page.locator('.sidebar').boundingBox();
  const main = await page.getByRole('main').boundingBox();
  expect(main.y).toBe(sidebar.y);
  expect(main.x).toBe(sidebar.x + sidebar.width);
  await expect(page.locator('link[rel="stylesheet"][href^="/static/frontend/assets/profile-"]')).toHaveCount(1);
  await page.getByRole('button', { name: 'Sign out' }).click();
  await expect(page).toHaveURL('/');
  await page.goto('/profile');
  await expect(page).toHaveURL('/login');
  const loginPassword = page.getByLabel('Enter your password');
  await page.getByLabel('Email or username').fill(username);
  await loginPassword.fill(password);
  await loginPassword.press('Enter');
  await expect(page.getByRole('alert')).toContainText('Invalid');
  await loginPassword.fill(newPassword);
  await loginPassword.press('Enter');
  await expect(page).toHaveURL('/dashboard');
});

test('Standalone chat keeps a pending reply in its original thread and reopens saved Markdown', async ({ page }) => {
  const headers = await register(page);
  const sid = await createSession(page, headers, 'Inverse operations', 'chat');
  const session = '/api/session/' + sid;
  const oldThread = session + '/thread/legacy-fixture';
  await expect(await page.request.post(oldThread + '/chat', {
    headers, data: { message: 'Show me a worked example' },
  })).toBeOK();

  await page.goto('/chat/' + sid);
  const threads = page.getByRole('navigation', { name: 'Chat threads' });
  const saved = threads.getByRole('button', { name: 'Show me a worked example', exact: true });
  await expect(saved).toHaveAttribute('aria-current', 'true');
  const chat = page.getByRole('main');
  await expect(chat.locator('.bubble-ai strong')).toHaveText('inverse operations');

  await threads.getByRole('button', { name: 'New chat' }).click();
  await expect(threads.getByRole('button', { name: 'New Chat', exact: true })).toHaveAttribute('aria-current', 'true');
  const composer = chat.getByRole('textbox', { name: 'Learn anything' });
  await composer.fill('One line');
  await composer.press('Shift+Enter');
  await composer.pressSequentially('Second line');
  await expect(composer).toHaveValue('One line\nSecond line');

  let releaseReply;
  const replyGate = new Promise(resolve => { releaseReply = resolve; });
  await page.route('**/thread/*/chat', async route => {
    await replyGate;
    await route.continue();
  }, { times: 1 });
  const submitted = page.waitForRequest(request => request.url().endsWith('/chat') && request.method() === 'POST');
  try {
    await composer.press('Enter');
    const request = await submitted;
    expect(request.postDataJSON().message).toBe('One line\nSecond line');
    await expect(threads.getByRole('button', { name: 'Close New Chat' })).toBeDisabled();
    await saved.click();
    await expect(chat.getByText('Show me a worked example')).toBeVisible();
    const response = page.waitForResponse(result => result.url() === request.url());
    releaseReply();
    expect((await response).status()).toBe(200);
    const completed = threads.getByRole('button', { name: 'One line Second line', exact: true });
    await expect(completed).toBeVisible();
    await expect(saved).toHaveAttribute('aria-current', 'true');
    await expect(chat.locator('.bubble-ai')).toHaveCount(1);
    await completed.click();
    await expect(chat.locator('.bubble-ai strong')).toHaveText('inverse operations');

    await page.reload();
    await expect(chat.locator('.bubble-ai strong')).toHaveText('inverse operations');
    const close = threads.getByRole('button', { name: 'Close One line Second line', exact: true });
    await page.route('**/thread/*/delete', route => route.fulfill({
      status: 503, json: { ok: false, error: 'Unavailable' },
    }), { times: 1 });
    await close.click();
    await expect(page.getByText('Delete failed', { exact: true })).toBeVisible();
    await expect(close).toBeEnabled();
    await close.click();
    await expect(page.getByText('Chat deleted', { exact: true })).toBeVisible();
    const { threads: stored } = await (await page.request.get(session + '/threads')).json();
    expect(stored.map(thread => thread.name)).toEqual(['Show me a worked example']);
  } finally {
    releaseReply();
  }
});

test('Standalone chat quizzes support explanation, scoring, retry, and saved history', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const headers = await register(page);
  const sid = await createSession(page, headers, 'Practice', 'chat');
  await page.goto('/chat/' + sid);
  await page.getByRole('button', { name: 'Quiz me on photosynthesis' }).click();
  await expect(page.getByText('Quiz · Question 1 of 2')).toBeVisible();
  await page.getByRole('button', { name: 'Multiplication' }).click();
  await expect(page.getByText(/Incorrect/)).toBeVisible();
  await page.getByRole('button', { name: 'Yes, explain' }).click();
  await expect(page.locator('.bubble-ai strong')).toHaveText('inverse operations');
  await page.getByRole('button', { name: 'Next →' }).click();
  await page.getByRole('button', { name: '4', exact: true }).click();
  await expect(page.getByText('✓ Correct! Two pairs make four.')).toBeVisible();
  await page.getByRole('button', { name: 'Skip' }).click();
  await page.getByRole('button', { name: 'See Results →' }).click();
  await expect(page.getByText('50%', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Retry' }).click();
  await expect(page.getByRole('button', { name: 'Subtraction' })).toBeEnabled();
  await page.getByRole('button', { name: 'Subtraction' }).click();
  await expect(page.getByText('✓ Correct! They are inverse operations.')).toBeVisible();

  await page.reload();
  await expect(page.getByText('Quiz completed — start a new one to practice again.')).toBeVisible();
  await expect(page.locator('.bubble-ai strong')).toHaveText('inverse operations');
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test('Topic study restores tutor replies and notes and supports practice and timed exams', async ({ page }) => {
  const headers = await register(page);
  const sid = await createSession(page, headers, 'Equations', 'topic');
  await page.goto('/session/' + sid);

  const tab = name => page.getByRole('tab', { name, exact: true });
  const chat = page.getByRole('tabpanel', { name: 'Chat' });
  await expect(chat).toContainText("I'm your AI tutor for Equations");
  const tutor = page.waitForRequest(request => request.url().endsWith('/tutor'));
  await chat.getByRole('button', { name: 'Explain the basics' }).click();
  expect((await tutor).postDataJSON()).toEqual({ question: 'Explain the basics', context: '' });
  await expect(chat.locator('.msg-bub strong').last()).toHaveText('inverse operations');

  await tab('Notes').click();
  const note = '## Review\n\nUse **subtraction**.';
  const draft = page.getByLabel('Study notes');
  await draft.fill('## Review\n\nUse subtraction.');
  await draft.evaluate(input => {
    const start = input.value.indexOf('subtraction');
    input.setSelectionRange(start, start + 'subtraction'.length);
  });
  await page.getByRole('button', { name: 'Bold', exact: true }).click();
  await expect(draft).toHaveValue(note);
  await page.getByRole('button', { name: 'Preview', exact: true }).click();
  await expect(page.locator('#notes-preview strong')).toHaveText('subtraction');
  await page.getByRole('button', { name: 'Save Notes' }).click();
  await expect(page.getByText('Saved!', { exact: true })).toBeVisible();

  await tab('Quiz').click();
  await page.getByRole('button', { name: '10 Qs' }).click();
  const quiz = page.waitForRequest(request => request.url().endsWith('/quiz'));
  await page.getByRole('button', { name: 'Generate Quiz' }).click();
  expect((await quiz).postDataJSON()).toEqual({ num_questions: 10, difficulty: 'intermediate' });
  const correct = page.getByRole('button', { name: 'A. Subtraction' });
  await page.getByRole('button', { name: 'B. Multiplication' }).click();
  await expect(correct).toHaveClass(/correct/);
  await expect(page.getByText('They are inverse operations.')).toBeVisible();

  const exam = page.locator('#exam-screen');
  async function startExam() {
    await page.getByRole('button', { name: 'New Exam', exact: true }).click();
    await page.getByLabel('Questions').selectOption('10');
    await page.getByLabel('Time limit').selectOption('15');
    await page.getByLabel('Difficulty').selectOption('easy');
    const request = page.waitForRequest(candidate => candidate.url().endsWith('/exam'));
    await page.getByRole('button', { name: 'Start Exam', exact: true }).click();
    expect((await request).postDataJSON()).toEqual({ num_questions: 10, time_limit: 15, difficulty: 'easy' });
    await expect(exam.getByText('Question 1 of 2')).toBeVisible();
  }

  await startExam();
  await exam.getByRole('button', { name: 'A. Subtraction' }).click();
  await exam.getByRole('button', { name: 'Next' }).click();
  await exam.getByRole('button', { name: 'Previous' }).click();
  await expect(exam.getByRole('button', { name: 'A. Subtraction' })).toHaveAttribute('aria-pressed', 'true');
  await exam.getByRole('button', { name: 'Next' }).click();
  await exam.getByRole('button', { name: 'Finish Exam' }).click();
  await expect(exam.getByText('50%', { exact: true })).toBeVisible();
  await exam.getByRole('button', { name: 'Close Exam', exact: true }).last().click();
  await expect(exam).toBeHidden();

  await page.clock.install();
  await startExam();
  await page.clock.fastForward(15 * 60_000 + 2000);
  await expect(exam.getByText('0%', { exact: true })).toBeVisible();
  await page.reload();
  await expect(chat.locator('.msg-bub strong').last()).toHaveText('inverse operations');
  await tab('Notes').click();
  await expect(draft).toHaveValue(note);
});

test('YouTube transcript timestamps seek and concept tabs preserve the active workspace', async ({ page }) => {
  const headers = await register(page);
  const sid = await createSession(page, headers, 'Equations lecture', 'youtube');
  const base = '/api/session/' + sid;
  const attached = await page.request.post(base + '/add_youtube', {
    headers, data: { url: 'https://youtu.be/dQw4w9WgXcQ' },
  });
  await expect(attached).toBeOK();
  const { job_id } = await attached.json();
  await expect.poll(async () => (await (await page.request.get(base + '/ingestion/' + job_id)).json()).status).toBe('succeeded');
  await page.route('https://www.youtube.com/embed/**', route => route.fulfill({
    contentType: 'text/html',
    body: '<p id="received"></p><script>window.addEventListener("message", event => {document.querySelector("p").textContent = event.data});</script>',
  }));
  await page.goto('/session/' + sid);
  const transcript = page.locator('#transcript-list');
  await expect(transcript.locator('.tr-item')).toHaveCount(2);
  await expect(transcript.locator('.tr-item').first()).toContainText('same operation on each side');
  await transcript.getByRole('button', { name: /0:32/ }).click();
  await expect(page.frameLocator('#yt-iframe').locator('#received')).toHaveText(
    JSON.stringify({ event: 'command', func: 'seekTo', args: [32, true] }),
  );
  await expect(transcript.getByRole('button', { name: /0:32/ })).toHaveClass(/active/);

  await page.getByRole('button', { name: 'Key Concepts', exact: true }).click();
  await page.getByRole('button', { name: 'Extract Key Concepts' }).click();
  await page.route('**/explain_concept', route => route.fulfill({
    status: 503, json: { ok: false, error: 'Please retry.' },
  }), { times: 1 });
  await transcript.getByRole('button', { name: 'Inverse operations' }).click();
  const concept = page.getByRole('tabpanel', { name: 'Inverse operations' });
  await expect(concept.getByText(/Could not generate explanation/)).toBeVisible();
  await concept.getByRole('button', { name: /Retry/ }).click();
  await expect(concept.locator('strong')).toHaveText('same operation');
  await expect(concept.getByRole('heading', { name: 'Definition' })).toBeVisible();
  await expect(concept.getByRole('listitem')).toHaveText('Subtract 3 from both sides of x + 3 = 7.');
  await expect(concept.getByRole('heading', { name: 'Key Takeaway' })).toBeVisible();
  await expect(concept).not.toContainText('{"explanation"');
  await page.getByRole('tab', { name: 'Chat', exact: true }).click();
  await page.getByRole('tab', { name: 'Inverse operations' }).click();
  await expect(concept.locator('strong')).toHaveText('same operation');
  await page.getByRole('button', { name: 'Close Inverse operations' }).click();
  await expect(page.getByRole('tab', { name: 'Chat', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.getByRole('button', { name: 'Supadata key', exact: true }).click();
  await page.getByRole('dialog', { name: 'Supadata key' }).getByLabel('Supadata API key').fill('browser-fixture-test-key');
  await page.getByRole('button', { name: 'Save key', exact: true }).click();
  await expect(page.getByText('API key saved.')).toBeVisible();
});
