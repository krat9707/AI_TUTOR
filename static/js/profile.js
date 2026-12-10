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
    .fromTo('#profile-banner',
      { opacity: 0, y: 16, scale: .98 },
      { opacity: 1, y: 0, scale: 1, duration: .4, ease: 'pop' }, .1)
    .fromTo('.stat-card',
      { opacity: 0, y: 14, scale: .97 },
      { opacity: 1, y: 0, scale: 1, duration: .34, stagger: .07, ease: 'pop' }, .25)
    .fromTo('.form-section',
      { opacity: 0, y: 12 },
      { opacity: 1, y: 0, duration: .35, stagger: .08 }, .38);
});

/* ── Avatar Upload ── */
function onAvatarFilePick(input) {
  const file = input.files[0];
  if (!file) return;
  if (file.size > 5 * 1024 * 1024) {
    showMsg('prof-err', 'File too large — max 5 MB.');
    return;
  }
  const reader = new FileReader();
  reader.onload = (e) => {
    const imgHtml = `<img src="${e.target.result}" alt="Preview" style="width:100%;height:100%;object-fit:cover;border-radius:inherit;" />`;
    document.getElementById('avatar-upload-preview').innerHTML = imgHtml;
    document.getElementById('pb-avatar-el').innerHTML = imgHtml;
    document.getElementById('sidebar-avatar-el').innerHTML = imgHtml;
  };
  reader.readAsDataURL(file);
  uploadAvatar(file);
}

async function uploadAvatar(file) {
  const fd = new FormData();
  fd.append('avatar', file);
  const r = await axiomFetch('/api/auth/upload_avatar', { method: 'POST', body: fd });
  const d = await r.json();
  if (d.ok) {
    showToast('Photo updated ✓');
  } else {
    showMsg('prof-err', d.error || 'Upload failed.');
  }
}

/* ── Profile ── */
async function saveProfile() {
  const name = document.getElementById('p-name').value.trim();
  const r = await axiomFetch('/api/auth/update_profile', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ full_name: name })
  });
  const d = await r.json();
  if (d.ok) {
    showMsg('prof-ok', 'Profile updated successfully.');
  } else {
    showMsg('prof-err', d.error || 'Something went wrong.');
  }
}

/* ── Password ── */
async function changePassword() {
  const cur  = document.getElementById('pw-cur').value;
  const nw   = document.getElementById('pw-new').value;
  const conf = document.getElementById('pw-conf').value;
  if (!cur || !nw) { showMsg('pw-err', 'All fields are required.'); return; }
  if (nw !== conf) { showMsg('pw-err', 'New passwords do not match.'); return; }
  const r = await axiomFetch('/api/auth/update_profile', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ current_password: cur, new_password: nw })
  });
  const d = await r.json();
  if (d.ok) {
    showMsg('pw-ok', 'Password updated successfully.');
    document.getElementById('pw-cur').value  = '';
    document.getElementById('pw-new').value  = '';
    document.getElementById('pw-conf').value = '';
  } else {
    showMsg('pw-err', d.error || 'Something went wrong.');
  }
}

/* ── Helpers ── */
function showMsg(id, msg) {
  const el = document.getElementById(id);
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 4500);
}

let _toastT;
function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('on');
  clearTimeout(_toastT);
  _toastT = setTimeout(() => el.classList.remove('on'), 3000);
}
