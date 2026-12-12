import { Sparkles } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';

export type Toast = (text: string) => void;

export function useStudyAction(onError: Toast) {
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  async function run(action: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      await action();
    } catch (error) {
      onError(error instanceof Error ? error.message : 'Something went wrong. Please try again.');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  return { busy, run };
}

export function StudyMarkdown({ id, className, html, text }: { id?: string; className: string; html?: string; text?: string }) {
  // The server renders generated content with raw HTML disabled.
  return html === undefined ? <div id={id} className={className}>{text}</div> :
    <div id={id} className={className} dangerouslySetInnerHTML={{ __html: html }} />;
}

export function Dots() {
  return <><span className="td" /><span className="td" /><span className="td" /></>;
}

export function GenerateButton({ id, title, busy, onClick, className = '' }: {
  id: string; title: string; busy: boolean; onClick: () => void; className?: string;
}) {
  return <button type="button" id={id} className={'gen-btn ' + className + (busy ? ' loading' : '')}
    disabled={busy} onClick={onClick}>
    <span className="gen-sp" />
    <span className="gen-lbl"><Sparkles size={13} aria-hidden="true" />{title}</span>
  </button>;
}

export function StudyDialog({ id, title, busy, onClose, children }: {
  id: string; title: string; busy: boolean; onClose: () => void; children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="modal" id={id} aria-labelledby={id + '-title'}
    onCancel={event => {
      event.preventDefault();
      if (!busy) onClose();
    }} onClick={event => {
      if (busy || event.target !== event.currentTarget) return;
      const bounds = event.currentTarget.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right ||
          event.clientY < bounds.top || event.clientY > bounds.bottom) onClose();
    }}>
    <h3 id={id + '-title'}>{title}</h3>
    {children}
  </dialog>;
}
