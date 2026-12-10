function togglePw(id, btnId) {
  const inp = document.getElementById(id);
  const isText = inp.type === 'text';
  inp.type = isText ? 'password' : 'text';
  document.getElementById(btnId).innerHTML = isText
    ? '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>'
    : '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>';
}

function showErr(msg) {
  const el = document.getElementById('alertErr');
  document.getElementById('alertErrText').textContent = msg;
  el.classList.add('show');
  document.getElementById('alertOk').classList.remove('show');
}
function showOk(msg) {
  const el = document.getElementById('alertOk');
  document.getElementById('alertOkText').textContent = msg;
  el.classList.add('show');
  document.getElementById('alertErr').classList.remove('show');
}
function setLoading(id, on) {
  const btn = document.getElementById(id);
  btn.classList.toggle('loading', on);
  btn.disabled = on;
}

// PASSWORD STRENGTH
const pwInp = document.getElementById('reg_password');
if (pwInp) {
  pwInp.addEventListener('input', () => {
    const pw = pwInp.value;
    const box = document.getElementById('pwStrength');
    if (!pw) { box.classList.remove('show'); return; }
    box.classList.add('show');
    let score = 0;
    if (pw.length >= 6) score++;
    if (pw.length >= 10) score++;
    if (/[A-Z]/.test(pw) && /[0-9]/.test(pw)) score++;
    if (/[^A-Za-z0-9]/.test(pw)) score++;
    const cls = score <= 1 ? 'w' : score <= 2 ? 'm' : 's';
    const labels = ['Too short','Weak','Fair','Strong','Very strong'];
    ['pb1','pb2','pb3','pb4'].forEach((id,i) => {
      const b = document.getElementById(id);
      b.className = 'pw-bar' + (i < score ? ' '+cls : '');
    });
    const lbl = document.getElementById('pwLabel');
    lbl.textContent = labels[score] || 'Too short';
    lbl.style.color = cls === 'w' ? 'var(--err)' : cls === 'm' ? '#f5a623' : 'var(--ok)';
  });
}

// LOGIN
const loginForm = document.getElementById('loginForm');
if (loginForm) {
  loginForm.addEventListener('submit', async e => {
    e.preventDefault();
    const identifier = document.getElementById('identifier').value.trim();
    const password   = document.getElementById('password').value;
    if (!identifier || !password) { showErr('Please fill in all fields.'); return; }
    setLoading('loginBtn', true);
    try {
      const res  = await axiomFetch('/api/auth/login', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({identifier,password}) });
      const data = await res.json();
      if (data.ok) { showOk('Logging you in…'); setTimeout(()=>window.location.href=data.redirect, 600); }
      else { showErr(data.error || 'Invalid credentials.'); setLoading('loginBtn', false); }
    } catch { showErr('Something went wrong. Please try again.'); setLoading('loginBtn', false); }
  });
}

// REGISTER
const registerForm = document.getElementById('registerForm');
if (registerForm) {
  registerForm.addEventListener('submit', async e => {
    e.preventDefault();
    const full_name = document.getElementById('full_name').value.trim();
    const username  = document.getElementById('username').value.trim();
    const email     = document.getElementById('email').value.trim();
    const password  = document.getElementById('reg_password').value;
    if (!username || !email || !password) { showErr('Please fill in all required fields.'); return; }
    if (password.length < 6) { showErr('Password must be at least 6 characters.'); return; }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { showErr('Please enter a valid email.'); return; }
    setLoading('registerBtn', true);
    try {
      const res  = await axiomFetch('/api/auth/register', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({full_name,username,email,password}) });
      const data = await res.json();
      if (data.ok) { showOk('Account created! Redirecting…'); setTimeout(()=>window.location.href=data.redirect, 800); }
      else { showErr(data.error || 'Registration failed.'); setLoading('registerBtn', false); }
    } catch { showErr('Something went wrong. Please try again.'); setLoading('registerBtn', false); }
  });
}
