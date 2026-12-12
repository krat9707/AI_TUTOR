import 'vite/modulepreload-polyfill';
import { Check, Clock, House, LayoutDashboard, Lock, LogOut, Pencil, ShieldCheck, Upload, User } from 'lucide-react';
import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { requestMutation } from '../api/client';
import '../styles/profile.css';

type ProfileData = {
  name: string;
  fullName: string;
  email: string;
  avatar: string;
  customAvatar: boolean;
  joined: string;
  year: string;
  sessions: number;
  interactions: number;
};
type Message = { kind: 'error' | 'success'; text: string };

const navigation = [
  { href: '/dashboard', label: 'Dashboard', Icon: LayoutDashboard },
  { href: '/history', label: 'History', Icon: Clock },
  { href: '/profile', label: 'Profile', Icon: User },
  { href: '/', label: 'Home', Icon: House },
];

function useMessage<T>(duration: number) {
  const [message, show] = useState<T>();
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => show(undefined), duration);
    return () => window.clearTimeout(timer);
  }, [message, duration]);
  return [message, show] as const;
}

function Feedback({ message }: { message?: Message }) {
  return message && <div className={'msg show ' + (message.kind === 'success' ? 'ok' : 'err')}
    role={message.kind === 'success' ? 'status' : 'alert'}>{message.text}</div>;
}

function Avatar({ src, label }: { src: string; label: string }) {
  return <img src={src} alt={label}
    style={{ width: '100%', height: '100%', objectFit: 'cover', borderRadius: 'inherit' }} />;
}

function Sidebar({ name, email, avatar, label }: { name: string; email: string; avatar: string; label: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useMessage<Message>(4500);

  async function signOut() {
    setBusy(true);
    try {
      const response = await requestMutation('/api/auth/logout', 'POST');
      if (response.ok) {
        location.assign('/');
        return;
      }
    } catch {
      // Keep the profile visible so the learner can retry.
    }
    setError({ kind: 'error', text: 'Could not sign out. Please try again.' });
    setBusy(false);
  }

  return <aside className="sidebar">
    <div className="sidebar-header"><a href="/" className="sidebar-logo">Axiom</a></div>
    <div className="sidebar-user">
      <div className="sidebar-avatar"><Avatar src={avatar} label={label} /></div>
      <div><div className="sidebar-user-name">{name}</div><div className="sidebar-user-email">{email || 'Student'}</div></div>
    </div>
    <nav className="sidebar-nav" aria-label="Main navigation">
      {navigation.map(({ href, label, Icon }) => <a href={href} key={href}
        className={href === '/profile' ? 'sidebar-link active' : 'sidebar-link'}
        aria-current={href === '/profile' ? 'page' : undefined}><Icon size={14} aria-hidden="true" />{label}</a>)}
      <button type="button" className="sidebar-link" disabled={busy} onClick={signOut}><LogOut size={14} aria-hidden="true" />Sign out</button>
      <Feedback message={error} />
    </nav>
    <div className="sidebar-footer"><span className="sidebar-version">Axiom · Beta</span></div>
  </aside>;
}

function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return <div className="field"><label className="field-label" htmlFor={id}>{label}</label>{children}</div>;
}

async function saveAccount(path: 'update_profile' | 'upload_avatar', payload: object, fallback: string) {
  const response = await requestMutation('/api/auth/' + path, 'POST', payload);
  const data: { ok?: boolean; error?: string; avatar_url?: string } = await response.json();
  if (!response.ok || !data.ok) throw new Error(data.error || fallback);
  return data;
}

function PasswordForm() {
  const [message, show] = useMessage<Message>(4500);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const current_password = fields.get('current_password');
    const new_password = fields.get('new_password');
    if (!current_password || !new_password) {
      show({ kind: 'error', text: 'All fields are required.' });
      return;
    }
    if (new_password !== fields.get('confirmation')) {
      show({ kind: 'error', text: 'New passwords do not match.' });
      return;
    }
    setBusy(true);
    show(undefined);
    try {
      await saveAccount('update_profile', { current_password, new_password }, 'Something went wrong.');
      show({ kind: 'success', text: 'Password updated successfully.' });
      form.reset();
    } catch (error) {
      show({ kind: 'error', text: error instanceof Error ? error.message : 'Something went wrong.' });
    } finally {
      setBusy(false);
    }
  }

  return <form className="form-section" id="form-password" onSubmit={submit}>
    <div className="fs-head">
      <div className="fs-icon"><Lock size={14} aria-hidden="true" /></div>
      <span className="fs-title">Change Password</span>
    </div>
    <Feedback message={message} />
    <Field id="pw-cur" label="Current password"><input className="field-input" id="pw-cur" name="current_password"
      type="password" placeholder="••••••••" autoComplete="current-password" /></Field>
    <div className="fields-row">
      <Field id="pw-new" label="New password"><input className="field-input" id="pw-new" name="new_password"
        type="password" placeholder="Min 6 characters" autoComplete="new-password" /></Field>
      <Field id="pw-conf" label="Confirm new password"><input className="field-input" id="pw-conf" name="confirmation"
        type="password" placeholder="Repeat new password" autoComplete="new-password" /></Field>
    </div>
    <button className="btn-save" type="submit" disabled={busy}><ShieldCheck size={13} aria-hidden="true" />Update password</button>
  </form>;
}

function ProfilePage({ user }: { user: ProfileData }) {
  const [displayName, setDisplayName] = useState(user.name);
  const [avatar, setAvatar] = useState(user.avatar);
  const [customAvatar, setCustomAvatar] = useState(user.customAvatar);
  const [preview, setPreview] = useState<File>();
  const [previewUrl, setPreviewUrl] = useState('');
  const [uploading, setUploading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, show] = useMessage<Message>(4500);
  const [toast, showToast] = useMessage<{ text: string }>(3000);
  const fileInput = useRef<HTMLInputElement>(null);
  const image = previewUrl || avatar;
  const imageLabel = customAvatar || previewUrl ? 'Profile photo' : 'Avatar';

  useEffect(() => {
    if (!preview) {
      setPreviewUrl('');
      return;
    }
    const url = URL.createObjectURL(preview);
    setPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [preview]);

  async function upload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = '';
    if (!file || uploading) return;
    if (file.size > 5 * 1024 * 1024) {
      show({ kind: 'error', text: 'File too large — max 5 MB.' });
      return;
    }
    setUploading(true);
    setPreview(file);
    show(undefined);
    const data = new FormData();
    data.append('avatar', file);
    try {
      const result = await saveAccount('upload_avatar', data, 'Upload failed.');
      if (!result.avatar_url) throw new Error('Upload failed.');
      setAvatar('/static/' + result.avatar_url);
      setCustomAvatar(true);
      showToast({ text: 'Photo updated ✓' });
    } catch (error) {
      show({ kind: 'error', text: error instanceof Error ? error.message : 'Upload failed.' });
    } finally {
      setPreview(undefined);
      setUploading(false);
    }
  }

  async function saveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const fields = new FormData(event.currentTarget);
    const full_name = String(fields.get('full_name') ?? '').trim();
    setSaving(true);
    show(undefined);
    try {
      await saveAccount('update_profile', { full_name }, 'Something went wrong.');
      if (full_name) setDisplayName(full_name);
      show({ kind: 'success', text: 'Profile updated successfully.' });
    } catch (error) {
      show({ kind: 'error', text: error instanceof Error ? error.message : 'Something went wrong.' });
    } finally {
      setSaving(false);
    }
  }

  const stats = [
    ['c-sessions', user.sessions, 'Study sessions'],
    ['c-interact', user.interactions, 'AI interactions'],
    ['c-since', user.year, 'Member since'],
  ] as const;

  return <>
    <Sidebar name={displayName} email={user.email} avatar={image} label={imageLabel} />
    <main className="main">
      <header className="topbar">
        <span className="topbar-title">Profile &amp; Account</span><div className="tb-gap" />
        <a href="/dashboard" className="tb-btn" title="Dashboard" aria-label="Dashboard"><LayoutDashboard size={16} aria-hidden="true" /></a>
      </header>
      <div className="page" id="page">
        <div className="profile-banner" id="profile-banner">
          <div className="pb-avatar"><Avatar src={image} label={imageLabel} /></div>
          <div className="pb-info">
            <div className="pb-name">{displayName}</div><div className="pb-email">{user.email}</div>
            <div className="pb-joined">Member since {user.joined}</div>
          </div>
        </div>
        <div className="stats-row" id="stats-row">
          {stats.map(([className, value, label]) => <div className={'stat-card ' + className} key={className}>
            <div className="stat-num">{value}</div><div className="stat-lbl">{label}</div>
          </div>)}
        </div>
        <form className="form-section" id="form-profile" onSubmit={saveProfile}>
          <div className="fs-head">
            <div className="fs-icon"><Pencil size={14} aria-hidden="true" /></div>
            <span className="fs-title">Edit Profile</span>
          </div>
          <Feedback message={message} />
          <div className="field">
            <span className="field-label">Profile Photo</span>
            <div style={{ display: 'flex', alignItems: 'center', gap: 16, marginTop: 4 }}>
              <button className="avatar-upload-preview" type="button" aria-label="Change profile photo" title="Click to change photo"
                disabled={uploading} onClick={() => fileInput.current?.click()}><Avatar src={image} label={imageLabel === 'Avatar' ? 'Avatar' : 'Preview'} /></button>
              <div>
                <button type="button" className="btn-choose-photo" disabled={uploading} onClick={() => fileInput.current?.click()}>
                  <Upload size={13} aria-hidden="true" />Upload photo
                </button>
                <div style={{ fontSize: 11, color: 'var(--g4)', marginTop: 6 }}>JPG, PNG, GIF or WEBP · max 5 MB</div>
              </div>
              <input type="file" id="avatar-file-input" accept=".jpg,.jpeg,.png,.gif,.webp,image/*"
                hidden ref={fileInput} onChange={upload} />
            </div>
          </div>
          <Field id="p-name" label="Full Name"><input className="field-input" id="p-name" name="full_name"
            type="text" defaultValue={user.fullName} placeholder="Your full name" /></Field>
          <Field id="p-email" label="Email address"><input className="field-input" id="p-email" type="email"
            value={user.email} disabled style={{ cursor: 'not-allowed' }} /></Field>
          <button className="btn-save" type="submit" disabled={saving}><Check size={13} aria-hidden="true" />Save changes</button>
        </form>
        <PasswordForm />
      </div>
    </main>
    <div className={toast ? 'toast on' : 'toast'} role="status">{toast?.text}</div>
  </>;
}

const root = document.getElementById('profile-root');
const payload = document.getElementById('profile-data')?.textContent;
if (root && payload) createRoot(root).render(<ProfilePage user={JSON.parse(payload)} />);
