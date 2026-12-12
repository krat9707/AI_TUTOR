import { useMemo, type RefObject } from 'react';
import { withHighlights } from '../reader/highlights';
import { studyPreview } from '../study/preview';
import type { PdfAnnotation } from './annotations';

function extractPages(source: string) {
  return source.split(/\n(?=\[Page \d+\])/).flatMap(part => {
    const marker = /^\[Page (\d+)\]\n?/.exec(part);
    const content = part.slice(marker?.[0].length || 0).trim();
    if (!marker && !content) return [];
    const html = studyPreview(content, false);
    const template = document.createElement('template');
    if (html === undefined) template.content.append(content);
    else template.innerHTML = html;
    return [{ page: marker?.[1], html: template.innerHTML, text: template.content.textContent || '' }];
  });
}

function ocrHighlights(pages: ReturnType<typeof extractPages>, annotations: PdfAnnotation[]) {
  return annotations.filter(item => item.page === 0).flatMap(item => {
    if (item.ocr) return [{ ...item, ...item.ocr }];
    // Older OCR highlights only stored their selected words.
    const index = pages.findIndex(page => page.text.includes(item.text));
    if (!item.text || index < 0) return [];
    const start = pages[index].text.indexOf(item.text);
    if (pages[index].text.indexOf(item.text, start + 1) >= 0 ||
        pages.slice(index + 1).some(page => page.text.includes(item.text))) return [];
    return [{ ...item, index, start, quote: item.text }];
  });
}

export function PdfOcr({ source, visible, annotations, region }: {
  source: string; visible: boolean; annotations: PdfAnnotation[]; region: RefObject<HTMLDivElement | null>;
}) {
  const pages = useMemo(() => extractPages(source), [source]);
  const marks = useMemo(() => ocrHighlights(pages, annotations), [pages, annotations]);
  return <div className="ocr-view" id="ocr-view" ref={region} hidden={!visible} tabIndex={0} aria-label="OCR text">
    {pages.length ? pages.map(({ page, html }, index) =>
      <div className="ocr-page" id={page ? 'ocr-page-' + page : undefined} key={index}>
        {page && <div className="ocr-page-label">Page {page}</div>}
        <div className="ocr-content" data-ocr-index={index}
          dangerouslySetInnerHTML={{ __html: withHighlights(html, marks.filter(mark => mark.index === index)) }} />
      </div>) : <p className="ocr-empty">No OCR content available.</p>}
  </div>;
}
