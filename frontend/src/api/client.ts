export async function mutate(path: string, method: 'POST' | 'DELETE', data?: object) {
  const url = new URL(path, window.location.origin);
  if (url.origin !== window.location.origin) {
    throw new Error('Axiom API requests must be same-origin');
  }
  const token = document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]')?.content;
  if (!token) throw new Error('Your session has expired. Sign in again.');

  const result = await fetch(url, {
    method,
    headers: { 'X-CSRF-Token': token, ...(data && { 'Content-Type': 'application/json' }) },
    body: data && JSON.stringify(data),
    credentials: 'same-origin',
    redirect: 'error',
  });
  if (result.status === 401 || result.status === 403) {
    throw new Error('Your session has expired. Sign in again.');
  }
  return result;
}
