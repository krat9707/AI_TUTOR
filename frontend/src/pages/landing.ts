function observeOnce(elements: Iterable<HTMLElement>, reveal: (element: HTMLElement) => void,
  threshold: number, rootMargin = '0px') {
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting || entry.intersectionRatio < threshold) continue;
      observer.unobserve(entry.target);
      reveal(entry.target as HTMLElement);
    }
  }, { threshold, rootMargin });
  for (const element of elements) observer.observe(element);
}

function animateCounter(element: HTMLElement) {
  const target = Number(element.dataset.count);
  const start = performance.now();
  function frame(now: number) {
    const progress = Math.min((now - start) / 2000, 1);
    const value = Math.round((1 - (1 - progress) ** 3) * target);
    if (value >= 1_000_000) element.textContent = (value / 1_000_000).toFixed(1) + 'M+';
    else if (value >= 1000) element.textContent = (value / 1000).toFixed(0) + 'K+';
    else element.textContent = value + (target < 1000 ? '+' : '');
    if (progress < 1) requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

function startCursor() {
  const cursor = document.getElementById('cursor');
  const ring = document.getElementById('cursor-ring');
  if (!cursor || !ring) return;

  let x = 0, y = 0, ringX = 0, ringY = 0, frame = 0;
  document.body.classList.add('custom-cursor');

  const moveRing = () => {
    ringX += (x - ringX) * .1;
    ringY += (y - ringY) * .1;
    ring.style.left = ringX + 'px';
    ring.style.top = ringY + 'px';
    frame = Math.abs(x - ringX) + Math.abs(y - ringY) > .5 ? requestAnimationFrame(moveRing) : 0;
  };

  document.addEventListener('mousemove', event => {
    x = event.clientX;
    y = event.clientY;
    cursor.style.left = x + 'px';
    cursor.style.top = y + 'px';
    cursor.style.opacity = '1';
    ring.style.opacity = '.6';
    if (!frame) frame = requestAnimationFrame(moveRing);
  });
  document.addEventListener('mouseleave', () => {
    cursor.style.opacity = '0';
    ring.style.opacity = '0';
    cancelAnimationFrame(frame);
    frame = 0;
  });
  document.addEventListener('click', event => {
    if (!event.detail) return;
    const burst = document.createElement('span');
    burst.className = 'cursor-burst';
    burst.style.left = event.clientX + 'px';
    burst.style.top = event.clientY + 'px';
    document.body.appendChild(burst);
    const animation = burst.animate([
      { transform: 'translate(-50%, -50%) scale(0)', opacity: .8 },
      { transform: 'translate(-50%, -50%) scale(1)', opacity: 0 },
    ], { duration: 500, easing: 'ease' });
    animation.onfinish = () => burst.remove();
  });
}

function startScrollEffects(reducedMotion: boolean) {
  const nav = document.getElementById('navbar');
  const blobs = [...document.querySelectorAll<HTMLElement>('.hero-blob')];
  const offsets = [[.04, .06], [-.03, .04], [.05, -.03]];
  function update() {
    const scrollY = window.scrollY;
    nav?.classList.toggle('scrolled', scrollY > 30);
    if (reducedMotion) return;
    blobs.forEach((blob, index) => {
      const [x, y] = offsets[index];
      blob.style.translate = (scrollY * x) + 'px ' + (scrollY * y) + 'px';
    });
  }
  window.addEventListener('scroll', update, { passive: true });
  update();
}

function playDemo(reducedMotion: boolean) {
  const typing = document.querySelector<HTMLElement>('.typing');
  const reply = document.getElementById('demo-reply');
  if (!typing || !reply || reducedMotion) return;
  reply.hidden = true;
  typing.hidden = false;
  window.setTimeout(() => {
    reply.hidden = false;
    typing.hidden = true;
    reply.animate([
      { opacity: 0, transform: 'translateY(10px)' },
      { opacity: 1, transform: 'translateY(0)' },
    ], { duration: 400, easing: 'ease' });
  }, 3500);
}

const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
startScrollEffects(reducedMotion);
playDemo(reducedMotion);
if (!reducedMotion) {
  if (window.matchMedia('(hover: hover) and (pointer: fine)').matches) startCursor();

  const hero = ['hbadge', 'htitle', 'hsub', 'hctas', 'hproof'];
  const delays = [200, 360, 500, 640, 760];
  hero.forEach((id, index) => {
    document.getElementById(id)?.animate([
      { opacity: 0, transform: 'translateY(' + (index === 0 ? 20 : 30) + 'px)' },
      { opacity: 1, transform: 'translateY(0)' },
    ], { duration: 600, delay: delays[index], easing: 'ease', fill: 'backwards' });
  });

  if ('IntersectionObserver' in window) {
    document.body.classList.add('has-reveals');
    const mockup = document.getElementById('mockup');
    if (mockup) observeOnce([mockup], element => element.classList.add('in'), .15);
    observeOnce(document.querySelectorAll('.reveal, .reveal-left, .reveal-right'),
      element => element.classList.add('in'), .12, '0px 0px -40px 0px');
    const counters = document.querySelectorAll<HTMLElement>('[data-count]');
    for (const counter of counters) counter.textContent = '0';
    observeOnce(counters, animateCounter, .5);
  }
}
