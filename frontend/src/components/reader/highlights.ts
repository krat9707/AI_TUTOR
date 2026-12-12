export const colors = {
  yellow: { label: 'Yellow', fill: '#ffd600' },
  blue: { label: 'Blue', fill: '#1a6eff' },
  green: { label: 'Green', fill: '#10b981' },
  pink: { label: 'Red', fill: '#e53935' },
};
export type Color = keyof typeof colors;
export type Highlight = { id: number; text: string; color: Color; start?: number; quote?: string };
export type Selection = { text: string; start: number; quote: string; bounds: DOMRect };
type TextMark = Omit<Highlight, 'color'> & { color: string };
type Location = { mark: TextMark; start: number; end: number };

export function loadHighlights(key: string): Highlight[] {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(key) || '[]');
    if (!Array.isArray(value)) return [];
    return value.filter(item => item && Number.isFinite(item.id) && typeof item.text === 'string' &&
      Object.hasOwn(colors, item.color));
  } catch {
    return [];
  }
}

function locate(mark: TextMark, source: string): Location | undefined {
  if (typeof mark.quote === 'string' && typeof mark.start === 'number') {
    if (Number.isInteger(mark.start) && mark.start >= 0 && mark.quote &&
        source.slice(mark.start, mark.start + mark.quote.length) === mark.quote) {
      return { mark, start: mark.start, end: mark.start + mark.quote.length };
    }
    return;
  }
  // Earlier versions kept only the selected words. Restore them when the location is unambiguous.
  const start = source.indexOf(mark.text);
  if (mark.text && start >= 0 && source.indexOf(mark.text, start + 1) === -1) {
    return { mark, start, end: start + mark.text.length };
  }
}

export function withHighlights(html: string, highlights: TextMark[]) {
  if (!highlights.length) return html;
  const template = document.createElement('template');
  template.innerHTML = html;
  const source = template.content.textContent || '';
  const locations = highlights.map(mark => locate(mark, source)).filter((item): item is Location => !!item).reverse();
  if (!locations.length) return html;

  // Collect the original text nodes before replacing them to keep offsets stable.
  const walk = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = [];
  while (walk.nextNode()) nodes.push(walk.currentNode as Text);
  let offset = 0;
  for (const node of nodes) {
    const start = offset;
    offset += node.length;
    const inside = locations.filter(item => item.start < offset && item.end > start);
    if (!inside.length) continue;

    const boundaries = new Set([start, offset]);
    for (const item of inside) {
      boundaries.add(Math.max(start, item.start));
      boundaries.add(Math.min(offset, item.end));
    }
    const positions = [...boundaries].sort((a, b) => a - b);
    const fragment = document.createDocumentFragment();
    for (let index = 0; index < positions.length - 1; index++) {
      const from = positions[index];
      const text = source.slice(from, positions[index + 1]);
      const winner = inside.find(item => item.start <= from && item.end > from);
      if (!winner) {
        fragment.append(text);
        continue;
      }
      const mark = document.createElement('mark');
      mark.dataset.color = winner.mark.color;
      mark.dataset.annId = String(winner.mark.id);
      mark.textContent = text;
      fragment.append(mark);
    }
    node.replaceWith(fragment);
  }
  return template.innerHTML;
}

export function snippetBounds(reader: HTMLElement, snippet: string): DOMRect | undefined {
  const prefix = snippet.slice(0, 20);
  let offset = (reader.textContent || '').indexOf(prefix);
  if (!prefix || offset < 0) return;
  const walk = document.createTreeWalker(reader, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const node = walk.currentNode as Text;
    if (offset < node.length) {
      const range = document.createRange();
      range.setStart(node, offset);
      range.setEnd(node, offset + 1);
      return range.getBoundingClientRect();
    }
    offset -= node.length;
  }
}

export function readSelection(reader: HTMLElement, selection: globalThis.Selection | null): Selection | undefined {
  if (!selection || selection.isCollapsed || !selection.rangeCount) return;
  const text = selection.toString().trim();
  const range = selection.getRangeAt(0);
  if (!text || !reader.contains(range.startContainer) || !reader.contains(range.endContainer)) return;
  const prefix = document.createRange();
  prefix.selectNodeContents(reader);
  prefix.setEnd(range.startContainer, range.startOffset);
  return { text, start: prefix.toString().length, quote: range.toString(), bounds: range.getBoundingClientRect() };
}
