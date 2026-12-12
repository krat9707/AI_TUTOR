import { requestMutation } from './client';
import { readStudyResponse } from './study';

export function pdfApi(sid: string) {
  const base = '/api/session/' + encodeURIComponent(sid);
  async function get<T>(endpoint: string, signal: AbortSignal) {
    return readStudyResponse<T>(await fetch(base + endpoint, { credentials: 'same-origin', redirect: 'error', signal }));
  }
  return {
    annotations: (signal: AbortSignal) => get<{ annotations: unknown }>('/annotations', signal),
    saveAnnotations: async (annotations: object[]) =>
      readStudyResponse(await requestMutation(base + '/annotations', 'POST', { annotations })),
    figures: (signal: AbortSignal) => get<{ figures: unknown }>('/ocr_figures', signal),
  };
}

export type PdfAPI = ReturnType<typeof pdfApi>;
