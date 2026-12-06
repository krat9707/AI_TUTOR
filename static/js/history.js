if (typeof lucide !== 'undefined') lucide.createIcons();

CustomEase.create("smooth", "M0,0 C0.16,0 0.17,0.96 0.48,0.98 0.7,1 0.84,1 1,1");
CustomEase.create("pop",    "M0,0 C0.12,0 0.16,1.12 0.5,1.04 0.7,1 0.84,1 1,1");



window.addEventListener('DOMContentLoaded', () => {
  if (typeof lucide !== 'undefined') lucide.createIcons();

  const tl = gsap.timeline({ defaults: { ease: 'smooth' } });
  tl
    .set('#page', { opacity: 1 })
    .fromTo('.topbar',
      { opacity: 0, y: -8 },
      { opacity: 1, y: 0, duration: .3 })
    .fromTo('.page-kicker, .page-h1, .page-sub',
      { opacity: 0, y: 12 },
      { opacity: 1, y: 0, duration: .4, stagger: .06 }, .1)
    .fromTo('.stat-card',
      { opacity: 0, y: 16, scale: .97 },
      { opacity: 1, y: 0, scale: 1, duration: .36, stagger: .07, ease: 'pop' }, .2)
    .fromTo('.toolbar',
      { opacity: 0, y: 8 },
      { opacity: 1, y: 0, duration: .3 }, .35)
    .fromTo('.s-card',
      { opacity: 0, y: 14, scale: .98 },
      { opacity: 1, y: 0, scale: 1, duration: .28, stagger: .05, ease: 'pop' }, .4);

  animateCount('stat-total', TOTAL);
  animateCount('stat-yt',    YT_COUNT);
  animateCount('stat-other', OTHER);
});

function animateCount(id, target) {
  const el = document.getElementById(id);
  if (!el || target === 0) { if (el) el.textContent = '0'; return; }
  gsap.fromTo({ val: 0 }, { val: target }, {
    duration: .9, ease: 'power2.out', delay: .3,
    onUpdate: function() { el.textContent = Math.round(this.targets()[0].val); }
  });
}

/* ── Filter / Search ── */
let activeFilter = 'all';
let searchQuery  = '';

function setFilter(type, btn) {
  activeFilter = type;
  document.querySelectorAll('.filter-pill').forEach(p => p.classList.remove('active'));
  btn.classList.add('active');
  applyFilters();
}

function onSearch(val) {
  searchQuery = val.toLowerCase().trim();
  applyFilters();
}

function applyFilters() {
  const cards = document.querySelectorAll('.s-card');
  let visible = 0;
  cards.forEach(card => {
    const typeMatch   = activeFilter === 'all' || card.dataset.type === activeFilter;
    const searchMatch = !searchQuery || card.dataset.topic.includes(searchQuery);
    const show = typeMatch && searchMatch;
    card.style.display = show ? '' : 'none';
    if (show) visible++;
  });
  const noRes = document.getElementById('no-results');
  if (noRes) noRes.style.display = visible === 0 ? 'block' : 'none';
}
