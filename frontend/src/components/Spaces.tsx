import { AlignLeft, BookOpen, FileText, Headphones, MessageCircle, PlayCircle } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { mutate } from '../api/client';

export const spaceTypes = {
  youtube: { label: 'YouTube', Icon: PlayCircle },
  pdf: { label: 'PDF', Icon: FileText },
  topic: { label: 'Topic', Icon: BookOpen },
  audio: { label: 'Audio', Icon: Headphones },
  text: { label: 'Text', Icon: AlignLeft },
  chat: { label: 'Chat', Icon: MessageCircle },
};

export type Space = {
  id: string;
  type: keyof typeof spaceTypes;
  title: string;
  category: string;
  level: string;
  date: string;
  messageCount: number;
};

export function DeleteSpaceDialog({
  space, onDismiss, onDeleted,
}: { space: Space; onDismiss: () => void; onDeleted: (space: Space) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  async function confirm() {
    setPending(true);
    setError('');
    try {
      const response = await mutate(`/api/session/${encodeURIComponent(space.id)}/delete`, 'DELETE');
      if (!response.ok) throw new Error('Could not delete this space. Try again.');
      dialog.current?.close();
      onDeleted(space);
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Could not delete this space. Try again.');
      setPending(false);
    }
  }

  return (
    <dialog
      className="delete-dialog"
      ref={dialog}
      aria-labelledby="delete-title"
      aria-describedby="delete-description"
      onClose={onDismiss}
      onCancel={event => { if (pending) event.preventDefault(); }}
    >
      <h2 id="delete-title">Delete this space?</h2>
      <p id="delete-description">“{space.title}” and its saved work will be permanently deleted.</p>
      {error && <p role="alert" className="history-error">{error}</p>}
      {pending && <p role="status">Deleting space…</p>}
      <div className="dialog-actions">
        <button type="button" autoFocus disabled={pending} onClick={() => dialog.current?.close()}>Cancel</button>
        <button type="button" className="delete-confirm" disabled={pending} onClick={confirm}>Delete space</button>
      </div>
    </dialog>
  );
}
