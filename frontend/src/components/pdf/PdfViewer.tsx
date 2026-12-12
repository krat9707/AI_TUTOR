import { ChevronDown, ChevronUp, FileText, FileX, LayoutList, Minus, Plus } from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask, TextLayer } from 'pdfjs-dist';
import type { PdfAnnotation } from './annotations';

declare const __PDFJS_PATH__: string;
type PdfLibrary = typeof import('pdfjs-dist');
type LoadedPdf = { library: PdfLibrary; document: PDFDocumentProxy };
type PDFMode = 'pdf' | 'ocr';
const initialScale = 1.2;

function useDocument(url: string) {
  const [pdf, setPdf] = useState<LoadedPdf>();
  const [error, setError] = useState('');
  useEffect(() => {
    if (!url) return;
    let closed = false;
    let task: PDFDocumentLoadingTask | undefined;
    const base = import.meta.env.BASE_URL + __PDFJS_PATH__;
    const script = base + 'legacy/build/pdf.min.mjs';
    void (async () => {
      try {
        const library: PdfLibrary = await import(/* @vite-ignore */ script);
        if (closed) return;
        library.GlobalWorkerOptions.workerSrc = base + 'legacy/build/pdf.worker.min.mjs';
        task = library.getDocument({
          url, cMapUrl: base + 'cmaps/', iccUrl: base + 'iccs/',
          standardFontDataUrl: base + 'standard_fonts/', wasmUrl: base + 'wasm/',
        });
        const document = await task.promise;
        if (!closed) setPdf({ library, document });
      } catch (error) {
        if (!closed) setError(error instanceof Error ? error.message : 'The document could not be opened.');
      }
    })();
    return () => {
      closed = true;
      void task?.destroy().catch(() => {});
    };
  }, [url]);
  return { pdf, error };
}

function PdfPage({ pdf, number, scale, fitWidth, visible, annotations, showOcr }: {
  pdf: LoadedPdf; number: number; scale: number; fitWidth?: number; visible: boolean;
  annotations?: PdfAnnotation[]; showOcr: () => void;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const text = useRef<HTMLDivElement>(null);
  const [dimensions, setDimensions] = useState({ width: 500, height: 650, userUnit: 1 });
  const [rendered, setRendered] = useState<string>();
  const [failure, setFailure] = useState<string>();
  const renderKey = scale + '/' + fitWidth;
  const adjustedScale = scale * Math.min(1, fitWidth ? fitWidth / (dimensions.width * initialScale) : 1);

  useEffect(() => {
    if (!visible) { setRendered(undefined); return; }
    const surface = canvas.current;
    const container = text.current;
    if (!surface || !container) return;
    let cancelled = false;
    let drawing: RenderTask | undefined;
    let textLayer: TextLayer | undefined;
    setFailure(undefined);

    void (async () => {
      try {
        const page = await pdf.document.getPage(number);
        if (cancelled) return;
        const unit = page.getViewport({ scale: 1 });
        setDimensions({ width: unit.width, height: unit.height, userUnit: unit.userUnit });
        const pageScale = scale * Math.min(1, fitWidth ? fitWidth / (unit.width * initialScale) : 1);
        const viewport = page.getViewport({ scale: pageScale });
        const ratio = Math.min(window.devicePixelRatio || 1, 2,
          Math.sqrt(8_000_000 / (viewport.width * viewport.height)));
        surface.width = Math.max(1, Math.floor(viewport.width * ratio));
        surface.height = Math.max(1, Math.floor(viewport.height * ratio));
        drawing = page.render({ canvas: surface, viewport, transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0] });
        textLayer = new pdf.library.TextLayer({ textContentSource: page.streamTextContent(), container, viewport });
        await Promise.all([drawing.promise, textLayer.render().catch(() => {
          if (!cancelled) container.replaceChildren();
        })]);
        if (!cancelled) setRendered(renderKey);
      } catch {
        if (!cancelled) setFailure(renderKey);
      }
    })();

    return () => {
      cancelled = true;
      drawing?.cancel();
      textLayer?.cancel();
    };
  }, [pdf, number, scale, fitWidth, renderKey, visible]);

  const ready = visible && rendered === renderKey;
  return <div className="pdf-page-wrap" id={'pdf-page-' + number} data-page={number}
    style={{
      width: dimensions.width * adjustedScale, height: dimensions.height * adjustedScale,
      '--total-scale-factor': adjustedScale * dimensions.userUnit,
    } as CSSProperties}>
    {!ready && <div className="pdf-page-placeholder">{failure === renderKey ?
      <button type="button" className="vtbtn" onClick={showOcr}>View OCR output instead</button> : 'Page ' + number}</div>}
    {visible && <div key={renderKey} hidden={!ready} className="pdf-rendered-page">
      <canvas ref={canvas} aria-label={'Page ' + number} />
      <div ref={text} className="pdf-text-layer active" data-page={number} />
      {ready && <div className="pdf-ann-layer" data-page={number} aria-hidden="true">
        {annotations?.map(annotation => annotation.rects.map(({ x, y, w, h }, index) =>
          <div className="pdf-highlight" data-color={annotation.color} data-ann-id={annotation.id}
            key={annotation.id + '-' + index} title={annotation.text.slice(0, 80)}
            style={{ left: x * 100 + '%', top: y * 100 + '%', width: w * 100 + '%', height: h * 100 + '%' }} />))}
      </div>}
    </div>}
  </div>;
}

export function pdfScrollBehavior(): ScrollBehavior {
  return matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
}

export function PdfViewer({ topic, url, mode, changeMode, ocrWordCount, annotations, jump, children }: {
  topic: string; url: string; mode: PDFMode; changeMode: (mode: PDFMode) => void; ocrWordCount: number;
  annotations: PdfAnnotation[]; jump?: { page: number }; children: ReactNode;
}) {
  const { pdf, error } = useDocument(url);
  const [current, setCurrent] = useState(1);
  const [scale, setScale] = useState(initialScale);
  const [mobileWidth, setMobileWidth] = useState<number>();
  const [visible, setVisible] = useState(new Set([1]));
  const viewer = useRef<HTMLDivElement>(null);
  const zoomAnchor = useRef<number | undefined>(undefined);
  const total = pdf?.document.numPages || 0;
  const pages = useMemo(() => Array.from({ length: total }, (_, index) => index + 1), [total]);
  const marks = useMemo(() => {
    const byPage = new Map<number, PdfAnnotation[]>();
    for (const item of annotations) {
      if (!byPage.has(item.page)) byPage.set(item.page, []);
      byPage.get(item.page)?.push(item);
    }
    return byPage;
  }, [annotations]);

  useEffect(() => {
    const element = viewer.current;
    if (!element || mode !== 'pdf') return;
    const resize = () => {
      setMobileWidth(matchMedia('(max-width: 720px)').matches ? Math.max(160, element.clientWidth - 16) : undefined);
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(element);
    return () => observer.disconnect();
  }, [mode]);

  useEffect(() => {
    const element = viewer.current;
    if (!element || !total || mode !== 'pdf') return;
    const observer = new IntersectionObserver(entries => setVisible(previous => {
      const next = new Set(previous);
      for (const entry of entries) {
        const number = Number((entry.target as HTMLElement).dataset.page);
        if (entry.isIntersecting) next.add(number);
        else next.delete(number);
      }
      return next;
    }), { root: element, rootMargin: '300px 0px' });
    for (const page of element.querySelectorAll('.pdf-page-wrap')) observer.observe(page);
    return () => observer.disconnect();
  }, [mode, total]);

  function goTo(page: number, behavior: ScrollBehavior) {
    const viewport = viewer.current;
    const target = viewport?.querySelector('#pdf-page-' + page);
    if (!viewport || !target) return;
    viewport.scrollTo({ top: viewport.scrollTop + target.getBoundingClientRect().top - viewport.getBoundingClientRect().top, behavior });
    setCurrent(page);
  }

  useLayoutEffect(() => {
    if (!jump || !total || mode !== 'pdf') return;
    goTo(jump.page, pdfScrollBehavior());
  }, [jump, mode, total]);

  useLayoutEffect(() => {
    if (zoomAnchor.current === undefined) return;
    goTo(zoomAnchor.current, 'auto');
    zoomAnchor.current = undefined;
  }, [scale]);

  function zoom(amount: number) {
    zoomAnchor.current = current;
    setScale(value => Math.max(0.5, Math.min(3, value + amount)));
  }

  function updatePage() {
    const viewport = viewer.current;
    if (!viewport) return;
    if (viewport.scrollTop >= viewport.scrollHeight - viewport.clientHeight - 2) {
      setCurrent(total);
      return;
    }
    const top = viewport.getBoundingClientRect().top;
    const threshold = top + Math.min(55, viewport.clientHeight / 3);
    for (const page of [...visible].sort((left, right) => left - right)) {
      const bounds = viewport.querySelector('#pdf-page-' + page)?.getBoundingClientRect();
      if (bounds && bounds.bottom > threshold && bounds.top < top + viewport.clientHeight) {
        setCurrent(page);
        break;
      }
    }
  }

  return <>
    <div className="reader-header">
      <span className="reader-title" title={topic}>{topic}</span>
      <div className="view-toggle" id="view-toggle" aria-label="Document view" role="group">
        {url && <button type="button" className={mode === 'pdf' ? 'vtbtn active' : 'vtbtn'} id="vt-pdf"
          aria-pressed={mode === 'pdf'} onClick={() => changeMode('pdf')}><FileText aria-hidden="true" />PDF</button>}
        <button type="button" className={mode === 'ocr' ? 'vtbtn active' : 'vtbtn'} id="vt-ocr"
          aria-pressed={mode === 'ocr'} onClick={() => changeMode('ocr')}><LayoutList aria-hidden="true" />OCR</button>
      </div>
      {mode === 'pdf' && <div className="pdf-controls" id="pdf-controls">
        <button type="button" className="pctrl-btn" title="Previous" disabled={!total || current <= 1}
          onClick={() => goTo(current - 1, pdfScrollBehavior())}><ChevronUp aria-hidden="true" /></button>
        <span className="page-info"><span id="current-page">{total ? current : '—'}</span> / <span id="total-pages">{total || '—'}</span></span>
        <button type="button" className="pctrl-btn" title="Next" disabled={!total || current >= total}
          onClick={() => goTo(current + 1, pdfScrollBehavior())}><ChevronDown aria-hidden="true" /></button>
        <div className="pctrl-sep" />
        <button type="button" className="pctrl-btn" title="Zoom out" disabled={!total || scale <= 0.5}
          onClick={() => zoom(-0.2)}><Minus aria-hidden="true" /></button>
        <span className="zoom-label" id="zoom-label">{Math.round(scale * 100 / initialScale)}%</span>
        <button type="button" className="pctrl-btn" title="Zoom in" disabled={!total || scale >= 3}
          onClick={() => zoom(0.2)}><Plus aria-hidden="true" /></button>
      </div>}
      <span className="reader-meta">{mode === 'ocr' && ocrWordCount > 0 &&
        ocrWordCount.toLocaleString() + ' words · ' + Math.ceil(ocrWordCount / 200) + ' min read'}</span>
    </div>
    <div ref={viewer} className="pdf-container" id="pdf-container" hidden={mode !== 'pdf'} tabIndex={0}
      aria-label="PDF pages" onScroll={updatePage}>
      {pdf ? pages.map(number => <PdfPage key={number} number={number} pdf={pdf} scale={scale} fitWidth={mobileWidth}
        visible={mode === 'pdf' && visible.has(number)} annotations={marks.get(number)} showOcr={() => changeMode('ocr')} />) :
        error ? <div className="pdf-unavailable"><FileX aria-hidden="true" /><p>Could not load PDF: {error}</p>
          <button type="button" className="vtbtn" onClick={() => changeMode('ocr')}>View OCR output instead</button>
        </div> : url && <div className="pdf-unavailable" role="status">Loading PDF…</div>}
    </div>
    {children}
  </>;
}
