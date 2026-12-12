import { requestMutation } from './client';

export type TutorReply = { result: string; result_html?: string };
export type TranscriptChunk = { start: number; text: string };
type Action = 'tutor' | 'summarize' | 'quiz' | 'exam' | 'save_notes' | 'key_concepts' | 'explain_concept' |
  'text_explain' | 'text_chapters';

export async function readStudyResponse<T>(response: Response): Promise<T> {
  const data = await response.json();
  if (!response.ok || !data.ok) throw new Error(data.error || 'The request failed.');
  return data;
}

export function studyApi(sessionId: string) {
  const base = '/api/session/' + encodeURIComponent(sessionId);
  return {
    async post<T = void>(action: Action, payload?: object): Promise<T> {
      return readStudyResponse<T>(await requestMutation(base + '/' + action, 'POST', payload));
    },
    async transcript(signal: AbortSignal) {
      const response = await fetch(base + '/transcript', { credentials: 'same-origin', redirect: 'error', signal });
      return readStudyResponse<{ chunks: TranscriptChunk[] }>(response);
    },
  };
}

export type StudyAPI = ReturnType<typeof studyApi>;
