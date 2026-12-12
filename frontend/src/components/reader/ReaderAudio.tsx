import { CirclePause, CirclePlay, Info, Pause, Play, Volume2, VolumeX } from 'lucide-react';
import { useEffect, useRef, useState, type RefObject } from 'react';
import type { Toast } from '../study/StudyControls';

export function ListenButton({ reader, toast, prepare }: {
  reader: RefObject<HTMLElement | null>; toast: Toast; prepare?: () => void;
}) {
  const speech = useRef<SpeechSynthesisUtterance | null>(null);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    function stop() {
      if (!speech.current) return;
      speech.current = null;
      window.speechSynthesis.cancel();
      setPlaying(false);
    }
    window.addEventListener('pagehide', stop);
    return () => {
      window.removeEventListener('pagehide', stop);
      stop();
    };
  }, []);

  function toggle() {
    if (!window.speechSynthesis || typeof window.SpeechSynthesisUtterance !== 'function') {
      toast('Your browser does not support text-to-speech');
      return;
    }
    if (speech.current) {
      speech.current = null;
      window.speechSynthesis.cancel();
      setPlaying(false);
      return;
    }
    prepare?.();
    const text = reader.current?.innerText.trim();
    if (!text) { toast('No text to read'); return; }
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.rate = 0.95;
    utterance.pitch = 1;
    utterance.lang = 'en-US';
    const reset = () => {
      if (speech.current !== utterance) return;
      speech.current = null;
      setPlaying(false);
    };
    utterance.onend = reset;
    utterance.onerror = reset;
    speech.current = utterance;
    setPlaying(true);
    window.speechSynthesis.speak(utterance);
  }

  const Icon = playing ? CirclePause : CirclePlay;
  return <button type="button" className={'listen-pill' + (playing ? ' playing' : '')} id="listen-btn" onClick={toggle}>
    <Icon aria-hidden="true" /><span>{playing ? 'Pause' : 'Listen'}</span>
  </button>;
}

function timeLabel(seconds: number) {
  return Math.floor(seconds / 60) + ':' + String(Math.floor(seconds % 60)).padStart(2, '0');
}

export function ReaderAudio({ url, toast }: { url: string; toast: Toast }) {
  const player = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);

  useEffect(() => {
    const audio = player.current;
    if (!audio) return;
    const pause = () => audio.pause();
    window.addEventListener('pagehide', pause);
    return () => {
      window.removeEventListener('pagehide', pause);
      pause();
    };
  }, []);

  function syncTime() {
    const audio = player.current;
    if (!audio) return;
    setTime(audio.currentTime);
    setDuration(Number.isFinite(audio.duration) ? audio.duration : 0);
  }

  function toggle() {
    const audio = player.current;
    if (!audio) return;
    if (audio.paused) void audio.play().catch(() => toast('Could not play audio'));
    else audio.pause();
  }

  if (!url) return <div className="ap-unavailable"><Info aria-hidden="true" />
    Audio file not available. Transcript shown below.
  </div>;

  const PlayIcon = playing ? Pause : Play;
  const VolumeIcon = muted ? VolumeX : Volume2;
  const fraction = duration ? Math.min(1, time / duration) : 0;
  return <div className="audio-player-bar" id="audio-player-bar">
    <audio ref={player} id="session-audio" src={url} preload="metadata" hidden
      onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)}
      onVolumeChange={event => setMuted(event.currentTarget.muted)}
      onTimeUpdate={syncTime} onDurationChange={syncTime} onLoadedMetadata={syncTime} onError={() => setUnavailable(true)} />
    {unavailable ? <p>Audio playback is unavailable. <a href={url} download>Download audio</a></p> : <>
      <button type="button" className="ap-btn" title="Play / Pause" aria-label={playing ? 'Pause' : 'Play'} onClick={toggle}>
        <PlayIcon aria-hidden="true" />
      </button>
      <div className="ap-track">
        <div className="ap-fill" aria-hidden="true" style={{ width: fraction * 100 + '%' }} />
        <div className="ap-thumb" aria-hidden="true" style={{ left: fraction * 100 + '%' }} />
        <input type="range" aria-label="Seek audio" aria-valuetext={timeLabel(time)}
          min={0} max={duration || 1} step="any" value={duration ? Math.min(time, duration) : 0}
          disabled={!duration} onChange={event => {
            if (player.current) player.current.currentTime = event.currentTarget.valueAsNumber;
            syncTime();
          }} />
      </div>
      <span className="ap-time">{timeLabel(time)} / {duration ? timeLabel(duration) : '--:--'}</span>
      <button type="button" className="ap-vol-btn" title={muted ? 'Unmute' : 'Mute'} onClick={() => {
        if (player.current) player.current.muted = !player.current.muted;
      }}><VolumeIcon aria-hidden="true" /></button>
    </>}
  </div>;
}
