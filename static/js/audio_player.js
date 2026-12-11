'use strict';

// ── Audio Player ───────────────────────────────────────────────────────────
function initAudioPlayer(){
  const audio=document.getElementById('session-audio');
  if(!audio)return;

  audio.addEventListener('timeupdate',apUpdateProgress);
  audio.addEventListener('loadedmetadata',apUpdateProgress);
  audio.addEventListener('ended',()=>{
    const playIcon=document.getElementById('ap-play-icon');
    if(playIcon){playIcon.dataset.lucide='play';lucide.createIcons();}
  });
  audio.addEventListener('error',()=>{
    const bar=document.getElementById('audio-player-bar');
    if(!bar)return;
    const fallback=document.createElement('p');
    fallback.append('Audio playback is unavailable. ');
    const download=document.createElement('a');
    download.href=audio.currentSrc||audio.src;
    download.download='';
    download.textContent='Download audio';
    fallback.appendChild(download);
    bar.replaceChildren(audio,fallback);
  },{once:true});
}

function apTogglePlay(){
  const audio=document.getElementById('session-audio');
  const icon=document.getElementById('ap-play-icon');
  if(!audio)return;
  if(audio.paused){
    audio.play().catch(()=>toast('Could not play audio'));
    if(icon){icon.dataset.lucide='pause';lucide.createIcons();}
  } else {
    audio.pause();
    if(icon){icon.dataset.lucide='play';lucide.createIcons();}
  }
}

function apSeek(e){
  const audio=document.getElementById('session-audio');
  const track=document.getElementById('ap-track');
  if(!audio||!track||!audio.duration)return;
  const rect=track.getBoundingClientRect();
  const pct=Math.max(0,Math.min(1,(e.clientX-rect.left)/rect.width));
  audio.currentTime=pct*audio.duration;
}

function apToggleMute(){
  const audio=document.getElementById('session-audio');
  const icon=document.getElementById('ap-vol-icon');
  if(!audio)return;
  audio.muted=!audio.muted;
  if(icon){
    icon.dataset.lucide=audio.muted?'volume-x':'volume-2';
    lucide.createIcons();
  }
}

function apUpdateProgress(){
  const audio=document.getElementById('session-audio');
  const fill=document.getElementById('ap-fill');
  const thumb=document.getElementById('ap-thumb');
  const timeEl=document.getElementById('ap-time');
  if(!audio)return;
  const pct=audio.duration?audio.currentTime/audio.duration*100:0;
  if(fill)fill.style.width=pct+'%';
  if(thumb)thumb.style.left=pct+'%';
  if(timeEl){
    const cur=_fmtTime(audio.currentTime);
    const dur=audio.duration&&isFinite(audio.duration)?_fmtTime(audio.duration):'--:--';
    timeEl.textContent=`${cur} / ${dur}`;
  }
}

function _fmtTime(secs){
  if(!secs||!isFinite(secs))return '0:00';
  const m=Math.floor(secs/60);
  const s=Math.floor(secs%60);
  return `${m}:${String(s).padStart(2,'0')}`;
}

window.addEventListener('DOMContentLoaded', initAudioPlayer);
