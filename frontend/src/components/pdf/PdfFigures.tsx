import { Download } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import type { PdfAPI } from '../../api/pdf';

type Figure = { src: string; page: number; extension: string };
const extensions = new Map([
  ['image/png', 'png'], ['image/jpeg', 'jpg'], ['image/webp', 'webp'], ['image/gif', 'gif'],
]);

export function usePdfFigures(api: PdfAPI) {
  const [figures, setFigures] = useState<Figure[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    void api.figures(controller.signal).then(({ figures }) => {
      if (controller.signal.aborted || !Array.isArray(figures)) return;
      setFigures(figures.flatMap(figure => {
        const extension = extensions.get(figure?.mime);
        if (!extension || typeof figure.b64 !== 'string' || !/^[A-Za-z0-9+/=]+$/.test(figure.b64)) return [];
        return [{ src: 'data:' + figure.mime + ';base64,' + figure.b64, page: Number(figure.page) || 0, extension }];
      }));
    }).catch(() => {});
    return () => controller.abort();
  }, [api]);
  return figures;
}

export function PdfFigures({ figures }: { figures: Figure[] }) {
  const [selected, setSelected] = useState<{ src: string; label: string }>();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (selected) dialog.current?.showModal(); }, [selected]);

  return <div className="tp-body">
    <div id="figures-grid">
      {figures.map((figure, index) => <div className="figure-card" key={index}>
        <button type="button" className="figure-preview" onClick={() => setSelected({ src: figure.src, label: 'Figure ' + (index + 1) })}>
          <img className="figure-img" src={figure.src} loading="lazy" alt={'Figure ' + (index + 1) + ' (Page ' + figure.page + ')'} />
        </button>
        <div className="figure-footer">
          <span className="figure-page-lbl">Page {figure.page}</span>
          <a className="figure-dl-btn" href={figure.src}
            download={'figure_p' + figure.page + '_' + (index + 1) + '.' + figure.extension}><Download aria-hidden="true" />Save</a>
        </div>
      </div>)}
    </div>
    {selected && <dialog className="fig-lightbox" ref={dialog} aria-label={selected.label}
      onClick={() => setSelected(undefined)} onCancel={event => { event.preventDefault(); setSelected(undefined); }}>
      <img src={selected.src} alt={selected.label} />
      <button type="button" className="figure-close" aria-label="Close figure">×</button>
    </dialog>}
  </div>;
}
