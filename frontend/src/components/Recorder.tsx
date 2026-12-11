import { useEffect, useRef, useState } from 'react';
import { Mic, Square } from 'lucide-react';

export function Recorder({ onReady }: { onReady: (file: File) => void }) {
  const recorder = useRef<MediaRecorder | null>(null);
  const active = useRef(true);
  const [state, setState] = useState<'idle' | 'requesting' | 'recording' | 'saving'>('idle');
  const [seconds, setSeconds] = useState(0);
  const [error, setError] = useState('');

  useEffect(() => () => {
    active.current = false;
    const current = recorder.current;
    if (current?.state === 'recording') current.stop();
    current?.stream.getTracks().forEach(track => track.stop());
  }, []);

  useEffect(() => {
    if (state !== 'recording') return;
    const timer = window.setInterval(() => setSeconds(value => value + 1), 1000);
    return () => clearInterval(timer);
  }, [state]);

  async function start() {
    setError('');
    setState('requesting');
    let stream: MediaStream | undefined;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!active.current) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      const device = new MediaRecorder(stream);
      recorder.current = device;
      const chunks: Blob[] = [];
      device.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
      device.onstop = () => {
        device.stream.getTracks().forEach(track => track.stop());
        if (!active.current) return;
        setState('idle');
        if (!chunks.length) return setError('No audio captured. Try again.');
        const type = chunks[0].type || device.mimeType;
        const extension = type.includes('mp4') ? 'm4a' : type.includes('ogg') ? 'ogg' : 'webm';
        onReady(new File(chunks, 'recording.' + extension, { type }));
      };
      device.start();
      setSeconds(0);
      setState('recording');
    } catch {
      stream?.getTracks().forEach(track => track.stop());
      setError('Microphone unavailable. Check microphone permissions or upload a recording.');
      setState('idle');
    }
  }

  return <>
    {state === 'recording' ?
      <button type="button" onClick={() => { setState('saving'); recorder.current?.stop(); }}>
        <Square /> Stop recording · {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')}
      </button> :
      <button type="button" disabled={state !== 'idle'} onClick={start}>
        <Mic />{state === 'requesting' ? 'Waiting for microphone…' : 'Start recording'}
      </button>}
    {error && <p role="alert">{error}</p>}
  </>;
}
