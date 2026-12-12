export function requestMutation(path: string, method: 'POST' | 'DELETE', data?: object) {
  const url = new URL(path, window.location.origin);
  if (url.origin !== window.location.origin) {
    throw new Error('Axiom API requests must be same-origin');
  }
  const token = document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]')?.content;
  if (!token) throw new Error('Your session has expired. Sign in again.');

  const json = data && !(data instanceof FormData);
  return fetch(url, {
    method,
    headers: { 'X-CSRF-Token': token, ...(json && { 'Content-Type': 'application/json' }) },
    body: json ? JSON.stringify(data) : data instanceof FormData ? data : undefined,
    credentials: 'same-origin',
    redirect: 'error',
  });
}

export async function mutate(path: string, method: 'POST' | 'DELETE', data?: object) {
  const result = await requestMutation(path, method, data);
  if (result.status === 401 || result.status === 403) {
    throw new Error('Your session has expired. Sign in again.');
  }
  return result;
}
