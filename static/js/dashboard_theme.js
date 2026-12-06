const html = document.documentElement;
const themeToggle = document.getElementById('theme-toggle');
const themeIcon = document.getElementById('theme-icon');

function getPreferredTheme() {
  const saved = localStorage.getItem('theme');
  if (saved) return saved;
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

function applyTheme(theme, animate = true) {
  if (animate) {
    html.classList.add('transitioning');
    setTimeout(() => html.classList.remove('transitioning'), 600);
  }
  if (theme === 'dark') {
    html.classList.remove('light');
    html.classList.add('dark');
    themeIcon.textContent = 'dark_mode';
  } else {
    html.classList.remove('dark');
    html.classList.add('light');
    themeIcon.textContent = 'light_mode';
  }
  localStorage.setItem('theme', theme);
  if (window.updateParticleTheme) window.updateParticleTheme(theme);
}

applyTheme(getPreferredTheme(), false);

themeToggle.addEventListener('click', () => {
  const current = html.classList.contains('dark') ? 'dark' : 'light';
  applyTheme(current === 'dark' ? 'light' : 'dark');
});

window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (e) => {
  if (!localStorage.getItem('theme')) applyTheme(e.matches ? 'dark' : 'light');
});
