'use strict';

// ── LISTEN (Web Speech API) ───────────────────────────────────────────────
let _ttsActive=false;
function toggleListen(){
  if(!('speechSynthesis' in window)){toast('Your browser does not support text-to-speech');return;}
  const btn=document.getElementById('listen-btn');
  const icon=document.getElementById('listen-icon');
  const label=document.getElementById('listen-label');
  if(_ttsActive){
    window.speechSynthesis.cancel();
    _ttsActive=false;
    btn.classList.remove('playing');
    icon.dataset.lucide='play-circle';
    label.textContent='Listen';
    lucide.createIcons();
    return;
  }
  // Get plain text from reader (strips HTML tags from reformatted content)
  const text=document.getElementById('reader-body')?.innerText||'';
  if(!text.trim()){toast('No text to read');return;}
  const utt=new SpeechSynthesisUtterance(text);
  utt.rate=0.95;
  utt.pitch=1;
  utt.lang='en-US';
  utt.onstart=()=>{
    _ttsActive=true;
    btn.classList.add('playing');
    icon.dataset.lucide='pause-circle';
    label.textContent='Pause';
    lucide.createIcons();
  };
  utt.onend=utt.onerror=()=>{
    _ttsActive=false;
    btn.classList.remove('playing');
    icon.dataset.lucide='play-circle';
    label.textContent='Listen';
    lucide.createIcons();
  };
  window.speechSynthesis.speak(utt);
}

// Stop TTS if user navigates away
window.addEventListener('beforeunload',()=>window.speechSynthesis?.cancel());
