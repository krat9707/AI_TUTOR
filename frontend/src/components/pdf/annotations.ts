import { useEffect, useRef, useState } from 'react';
import type { PdfAPI } from '../../api/pdf';
import { readSelection, type Color } from '../reader/highlights';

type PdfColor = Exclude<Color, 'pink'> | 'red';
type Rect = { x: number; y: number; w: number; h: number };
type OcrLocation = { index: number; start: number; quote: string };
export type PdfAnnotation = { id: number; color: PdfColor; text: string; page: number; rects: Rect[]; ocr?: OcrLocation };
export type PdfSelection = Omit<PdfAnnotation, 'id' | 'color'> & { bounds: DOMRect };

function isRect(value: unknown): value is Rect {
  if (!value || typeof value !== 'object') return false;
  const rect = value as Partial<Rect>;
  return [rect.x, rect.y, rect.w, rect.h].every(Number.isFinite) && rect.w! > 0 && rect.h! > 0;
}

function readAnnotations(value: unknown): PdfAnnotation[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item: Partial<PdfAnnotation> | null) => {
    if (!item || !Number.isSafeInteger(item.id) || typeof item.text !== 'string' ||
        typeof item.page !== 'number' || !Number.isSafeInteger(item.page) || item.page < 0) return [];
    const { id, text, page, rects, color, ocr } = item;
    return [{
      id: id!, text, page, color: color === 'blue' || color === 'green' || color === 'red' ? color : 'yellow',
      rects: Array.isArray(rects) ? rects.filter(isRect) : [],
      ocr: ocr && Number.isInteger(ocr.index) && ocr.index >= 0 &&
        Number.isInteger(ocr.start) && ocr.start >= 0 && typeof ocr.quote === 'string' ? ocr : undefined,
    }];
  });
}

export function usePdfAnnotations(api: PdfAPI, sid: string) {
  const key = 'ann_' + sid;
  const [items, setItems] = useState<PdfAnnotation[]>([]);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const current = useRef<PdfAnnotation[]>([]);
  const queue = useRef(Promise.resolve());

  useEffect(() => {
    const controller = new AbortController();
    function load(annotations: PdfAnnotation[]) {
      if (controller.signal.aborted) return;
      current.current = annotations;
      setItems(annotations);
      setReady(true);
    }
    void api.annotations(controller.signal).then(({ annotations }) => load(readAnnotations(annotations))).catch(() => {
      try { load(readAnnotations(JSON.parse(sessionStorage.getItem(key) || '[]'))); }
      catch { load([]); }
    });
    return () => controller.abort();
  }, [api, key]);

  function save(next: PdfAnnotation[]) {
    current.current = next;
    setItems(next);
    try { sessionStorage.setItem(key, JSON.stringify(next)); }
    catch { /* The server remains the primary store. */ }
    queue.current = queue.current.then(async () => {
      try {
        await api.saveAnnotations(next);
        if (current.current === next) setFailed(false);
      } catch {
        if (current.current === next) setFailed(true);
      }
    });
  }

  return {
    items, ready, failed,
    add(selection: PdfSelection, color: Color) {
      const { text, page, rects, ocr } = selection;
      const id = current.current.reduce((latest, annotation) => Math.max(latest, annotation.id + 1), Date.now());
      save([...current.current, { id, text, page, rects, ocr, color: color === 'pink' ? 'red' : color }]);
    },
    remove: (id: number) => save(current.current.filter(item => item.id !== id)),
    retry: () => save(current.current),
  };
}

function elementAt(node: Node) {
  return node instanceof Element ? node : node.parentElement;
}

export function selectedPdfPassage(reader: HTMLElement, mode: 'pdf' | 'ocr'): PdfSelection | undefined {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || !selection.rangeCount) return;
  const range = selection.getRangeAt(0).cloneRange();
  if (!reader.contains(range.startContainer) || !reader.contains(range.endContainer)) return;

  if (mode === 'ocr') {
    const content = elementAt(range.startContainer)?.closest<HTMLElement>('.ocr-content');
    if (!content) return;
    const selected = readSelection(content, selection);
    if (selected) {
      const { text, bounds, start, quote } = selected;
      return { text, bounds, page: 0, rects: [], ocr: { index: Number(content.dataset.ocrIndex), start, quote } };
    }
    return;
  }

  const wrap = elementAt(range.startContainer)?.closest<HTMLElement>('.pdf-page-wrap');
  const layer = wrap?.querySelector('.pdf-text-layer');
  if (!wrap || !layer || !range.intersectsNode(layer)) return;

  // WebKit can include the page wrapper in a first-word selection.
  const layerRange = document.createRange();
  layerRange.selectNodeContents(layer);
  if (range.compareBoundaryPoints(Range.START_TO_START, layerRange) < 0) {
    range.setStart(layerRange.startContainer, layerRange.startOffset);
  }
  if (range.compareBoundaryPoints(Range.END_TO_END, layerRange) > 0) {
    range.setEnd(layerRange.endContainer, layerRange.endOffset);
  }
  const text = range.toString().trim();
  if (!text) return;
  const page = wrap.getBoundingClientRect();
  if (!page.width || !page.height) return;
  const rects = Array.from(range.getClientRects()).flatMap(rect => {
    const x = (Math.max(page.left, rect.left) - page.left) / page.width;
    const y = (Math.max(page.top, rect.top) - page.top) / page.height;
    const w = (Math.min(page.right, rect.right) - page.left) / page.width - x;
    const h = (Math.min(page.bottom, rect.bottom) - page.top) / page.height - y;
    return w > 0 && h > 0 && (w < 0.99 || h < 0.99) ? [{ x, y, w, h }] : [];
  });
  return { page: Number(wrap.dataset.page), text, bounds: range.getBoundingClientRect(), rects };
}
