import { requestMutation } from './client';

export type Thread = { id: string; name: string };
export type Message = { role: 'user' | 'assistant'; content: string };
export type SavedMessage = Message & { kind?: string; content_html?: string };
type Reply = { result: string; result_html?: string; thread_name?: string };

export class ChatRequestError extends Error {}

async function read<T>(response: Response): Promise<T> {
  const data = await response.json();
  if (!response.ok || !data.ok) throw new ChatRequestError(data.error || 'Unknown');
  return data;
}

export function chatApi(sessionId: string) {
  const base = '/api/session/' + encodeURIComponent(sessionId);
  const thread = (id: string) => base + '/thread/' + encodeURIComponent(id);

  async function get<T>(path: string, signal: AbortSignal) {
    return read<T>(await fetch(path, { credentials: 'same-origin', redirect: 'error', signal }));
  }

  async function post<T>(path: string, body?: object) {
    return read<T>(await requestMutation(path, 'POST', body));
  }

  return {
    list: (signal: AbortSignal) => get<{ threads: Thread[] }>(base + '/threads', signal),
    messages: (id: string, signal: AbortSignal) => get<{ messages: SavedMessage[] }>(thread(id) + '/messages', signal),
    async create(): Promise<Thread> {
      const data = await post<{ thread_id: string; name: string }>(base + '/thread/new');
      return { id: data.thread_id, name: data.name };
    },
    async remove(id: string) {
      await read(await requestMutation(thread(id) + '/delete', 'DELETE'));
    },
    send: (target: Thread, message: string, history: Message[]) =>
      post<Reply>(thread(target.id) + '/chat', { message, history, thread_name: target.name }),
    quiz: (target: Thread, topic: string) => post<Reply>(thread(target.id) + '/quiz', {
      topic, num_questions: 5, difficulty: 'intermediate', thread_name: target.name,
    }),
  };
}

export type ChatAPI = ReturnType<typeof chatApi>;
