// CURSOR
const cur = document.getElementById('cursor');
const ring = document.getElementById('cursor-ring');
let mx=0,my=0,rx=0,ry=0;
document.addEventListener('mousemove',e=>{
  mx=e.clientX; my=e.clientY;
  cur.style.left=mx+'px'; cur.style.top=my+'px';
  cur.style.opacity='1';
  ring.style.opacity='.6';
});
document.addEventListener('mouseleave',()=>{
  cur.style.opacity='0'; ring.style.opacity='0';
});
function animRing(){
  rx+=(mx-rx)*.10; ry+=(my-ry)*.10;
  ring.style.left=rx+'px'; ring.style.top=ry+'px';
  requestAnimationFrame(animRing);
}
animRing();
// Click burst
document.addEventListener('click',e=>{
  const burst = document.createElement('div');
  burst.style.cssText='position:fixed;width:60px;height:60px;border:2px solid var(--accent);border-radius:50%;pointer-events:none;z-index:9997;left:'+e.clientX+'px;top:'+e.clientY+'px;transform:translate(-50%,-50%) scale(0);opacity:.8;transition:transform .5s ease,opacity .5s ease';
  document.body.appendChild(burst);
  requestAnimationFrame(()=>{burst.style.transform='translate(-50%,-50%) scale(1)';burst.style.opacity='0'});
  setTimeout(()=>burst.remove(),600);
});

// NAV SCROLL
const nav = document.getElementById('navbar');
window.addEventListener('scroll',()=>{
  nav.classList.toggle('scrolled', window.scrollY > 30);
});

// HERO ENTRANCE
function animateIn(el, delay=0){
  setTimeout(()=>{
    el.style.transition='opacity .6s ease, transform .6s ease';
    el.style.opacity='1';
    el.style.transform='translateY(0)';
  }, delay);
}
animateIn(document.getElementById('hbadge'), 200);
animateIn(document.getElementById('htitle'), 360);
animateIn(document.getElementById('hsub'), 500);
animateIn(document.getElementById('hctas'), 640);
animateIn(document.getElementById('hproof'), 760);

// MOCKUP ENTRANCE
const mockup = document.getElementById('mockup');
const mo = new IntersectionObserver(entries=>{
  entries.forEach(e=>{
    if(e.isIntersecting){
      e.target.style.opacity='1';
      e.target.style.transform='perspective(1000px) rotateX(0deg) translateY(0)';
      mo.unobserve(e.target);
    }
  });
},{threshold:.15});
mockup.style.opacity='0';
mockup.style.transform='perspective(1000px) rotateX(8deg) translateY(40px)';
mockup.style.transition='opacity .8s ease, transform .8s ease';
mo.observe(mockup);

// SCROLL REVEAL
const reveals = document.querySelectorAll('.reveal,.reveal-left,.reveal-right');
const ro = new IntersectionObserver(entries=>{
  entries.forEach(e=>{
    if(e.isIntersecting){
      e.target.classList.add('in');
      ro.unobserve(e.target);
    }
  });
},{threshold:.12,rootMargin:'0px 0px -40px 0px'});
reveals.forEach(el=>ro.observe(el));

// COUNTER ANIMATION
function animCount(el, target, duration=2000){
  const start = performance.now();
  const isLarge = target >= 1000;
  function update(now){
    const prog = Math.min((now-start)/duration, 1);
    const ease = 1-Math.pow(1-prog, 3);
    const val = Math.round(ease * target);
    if(isLarge){
      if(val >= 1000000) el.textContent = (val/1000000).toFixed(1)+'M+';
      else if(val >= 1000) el.textContent = (val/1000).toFixed(0)+'K+';
      else el.textContent = val;
    } else {
      el.textContent = val.toLocaleString()+'+';
    }
    if(prog < 1) requestAnimationFrame(update);
  }
  requestAnimationFrame(update);
}
const counters = document.querySelectorAll('[data-count]');
const co = new IntersectionObserver(entries=>{
  entries.forEach(e=>{
    if(e.isIntersecting){
      animCount(e.target, +e.target.dataset.count);
      co.unobserve(e.target);
    }
  });
},{threshold:.5});
counters.forEach(el=>co.observe(el));

// SMOOTH PARALLAX on hero blobs
window.addEventListener('scroll',()=>{
  const y = window.scrollY;
  document.querySelector('.blob1').style.transform=`translate(${y*.04}px,${y*.06}px) scale(1)`;
  document.querySelector('.blob2').style.transform=`translate(${-y*.03}px,${y*.04}px) scale(1)`;
  document.querySelector('.blob3').style.transform=`translate(${y*.05}px,${-y*.03}px) scale(1)`;
});

// TYPING LOOP in mockup chat
const typing = document.querySelector('.typing');
const newMsg = {role:'ai',text:'Would you like me to generate a quiz on Chapter 7, or shall we explore another topic?'};
setTimeout(()=>{
  if(typing){
    const b = document.createElement('div');
    b.className='cbubble ai';
    b.innerHTML='<div class="cbubble-label">Axiom</div>'+newMsg.text;
    b.style.opacity='0';
    b.style.transform='translateY(10px)';
    b.style.transition='all .4s ease';
    typing.parentNode.insertBefore(b, typing);
    typing.style.display='none';
    setTimeout(()=>{b.style.opacity='1';b.style.transform='translateY(0)'},50);
  }
}, 3500);
