export type Question = {
  question: string;
  options: string[];
  correct: number;
  explanation: string;
};

function correctIndex(answer: unknown, options: string[]) {
  const text = String(answer ?? '').trim();
  if (!text) return -1;
  const letter = text.match(/^([a-d])(?:[.)]|$)/i);
  if (letter) return letter[1].toUpperCase().charCodeAt(0) - 65;
  if (/^[0-3]$/.test(text)) return Number(text);
  const match = text.toLowerCase();
  const exact = options.findIndex(option => option.toLowerCase() === match);
  return exact >= 0 ? exact : options.findIndex(option => {
    const candidate = option.toLowerCase();
    return candidate.includes(match) || match.includes(candidate);
  });
}

export function parseQuiz(input: unknown): Question[] {
  let value = input;
  if (typeof input === 'string') value = parseJson(input);
  if (!Array.isArray(value)) return [];
  return value.flatMap(parseQuestion);
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    const array = text.match(/\[[\s\S]*\]/);
    if (!array) return [];
    try {
      return JSON.parse(array[0]);
    } catch {
      return [];
    }
  }
}

function parseQuestion(item: unknown): Question[] {
  if (!item || typeof item !== 'object' || !('question' in item) || !('options' in item)) return [];
  const { question, options } = item;
  if (typeof question !== 'string' || !Array.isArray(options) ||
    !options.length || !options.every((option: unknown) => typeof option === 'string')) return [];
  const answer = ('answer' in item ? item.answer : undefined) ??
    ('correct_answer' in item ? item.correct_answer : undefined);
  const explanation = 'explanation' in item && typeof item.explanation === 'string' ? item.explanation : '';
  return [{ question, options, correct: correctIndex(answer, options), explanation }];
}
