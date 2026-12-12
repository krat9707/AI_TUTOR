import { marked } from 'marked';

declare function axiomMarkdown(text: string, options: object, parse: (input: string, options: object) => string): string;

export function studyPreview(text: string, breaks = true): string | undefined {
  try {
    return axiomMarkdown(text, { breaks, gfm: true }, (input, options) =>
      marked.parse(input, { ...options, async: false }));
  } catch {
    return undefined;
  }
}
