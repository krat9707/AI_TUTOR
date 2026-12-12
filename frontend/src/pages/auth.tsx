import 'vite/modulepreload-polyfill';
import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { requestMutation } from '../api/client';

type AuthMode = 'login' | 'register';
type Notice = { kind: 'error' | 'success'; text: string };

function NoticeIcon({ success }: { success: boolean }) {
  return <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    {success ? <polyline points="20 6 9 17 4 12" /> :
      <><circle cx="12" cy="12" r="10" /><line x1="12" y1="8" x2="12" y2="12" /><line x1="12" y1="16" x2="12.01" y2="16" /></>}
  </svg>;
}

function GoogleLink() {
  return <a href="/auth/google" className="google-btn">
    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 48 48"><path fill="#FFC107" d="M43.6 20.1H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.1 7.9 3l5.7-5.7C34.1 6.5 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.6-.4-3.9z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.5 16.1 18.9 13 24 13c3.1 0 5.8 1.1 7.9 3l5.7-5.7C34.1 6.5 29.3 4 24 4 16.3 4 9.6 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.3 35.5 26.8 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.1H42V20H24v8h11.3c-.8 2.3-2.3 4.2-4.3 5.5l6.2 5.2C36.9 37.1 44 32 44 24c0-1.3-.1-2.6-.4-3.9z"/></svg>
    Continue with Google
  </a>;
}

function Field({ children }: { children: ReactNode }) {
  return <div className="field"><div className="input-wrap">{children}</div></div>;
}

function PasswordStrength({ password }: { password: string }) {
  const score = [
    password.length >= 6, password.length >= 10,
    /[A-Z]/.test(password) && /[0-9]/.test(password), /[^A-Za-z0-9]/.test(password),
  ].filter(Boolean).length;
  const tone = score <= 1 ? 'w' : score === 2 ? 'm' : 's';
  const color = { w: 'var(--err)', m: '#f5a623', s: 'var(--ok)' }[tone];
  return <div className={password ? 'pw-strength show' : 'pw-strength'} id="pwStrength">
    <div className="pw-bars" aria-hidden="true">{[0, 1, 2, 3].map(index =>
      <div className={index < score ? 'pw-bar ' + tone : 'pw-bar'} key={index} />)}
    </div>
    <div className="pw-label" style={{ color }}>{['Too short', 'Weak', 'Fair', 'Strong', 'Very strong'][score]}</div>
  </div>;
}

function PasswordField({ register }: { register: boolean }) {
  const [visible, setVisible] = useState(false);
  const [password, setPassword] = useState('');
  const id = register ? 'reg_password' : 'password';
  const label = register ? 'Create a password' : 'Enter your password';
  return <div className="field">
    <div className="input-wrap">
      <input name="password" id={id} type={visible ? 'text' : 'password'} className="has-toggle"
        aria-label={label} placeholder={label} autoComplete={register ? 'new-password' : 'current-password'}
        onChange={register ? event => setPassword(event.target.value) : undefined} />
      <button type="button" className="pw-eye" aria-label={visible ? 'Hide password' : 'Show password'}
        aria-controls={id} onClick={() => setVisible(value => !value)}>
        <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          {visible ? <>
            <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24" />
            <line x1="1" y1="1" x2="23" y2="23" />
          </> : <><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" /><circle cx="12" cy="12" r="3" /></>}
        </svg>
      </button>
    </div>
    {register && <PasswordStrength password={password} />}
  </div>;
}

function credentials(form: HTMLFormElement, mode: AuthMode) {
  const fields = new FormData(form);
  const read = (key: string) => String(fields.get(key) ?? '');
  const password = read('password');
  if (mode === 'login') {
    const identifier = read('identifier').trim();
    if (!identifier || !password) throw new Error('Please fill in all fields.');
    return { identifier, password };
  }
  const full_name = read('full_name').trim();
  const username = read('username').trim();
  const email = read('email').trim();
  if (!username || !email || !password) throw new Error('Please fill in all required fields.');
  if (password.length < 6) throw new Error('Password must be at least 6 characters.');
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) throw new Error('Please enter a valid email.');
  return { full_name, username, email, password };
}

function AuthPage({ mode }: { mode: AuthMode }) {
  const login = mode === 'login';
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>();
  const success = notice?.kind === 'success';

  useEffect(() => {
    if (!success) return;
    const timeout = window.setTimeout(() => window.location.assign('/dashboard'), login ? 600 : 800);
    return () => window.clearTimeout(timeout);
  }, [success, login]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    let data: ReturnType<typeof credentials>;
    try {
      data = credentials(event.currentTarget, mode);
    } catch (error) {
      if (error instanceof Error) setNotice({ kind: 'error', text: error.message });
      return;
    }

    setBusy(true);
    try {
      const response = await requestMutation('/api/auth/' + mode, 'POST', data);
      const result = await response.json();
      if (response.ok && result.ok) {
        setNotice({ kind: 'success', text: login ? 'Logging you in…' : 'Account created! Redirecting…' });
        return;
      }
      setNotice({ kind: 'error', text: result.error || (login ? 'Invalid credentials.' : 'Registration failed.') });
    } catch {
      setNotice({ kind: 'error', text: 'Something went wrong. Please try again.' });
    }
    setBusy(false);
  }

  return <>
    <div className="topbar"><div className="topbar-left">
      <button className="menu-btn" aria-label="Menu">
        <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round">
          <line x1="3" y1="6" x2="21" y2="6" /><line x1="3" y1="12" x2="21" y2="12" /><line x1="3" y1="18" x2="21" y2="18" />
        </svg>
      </button>
      <a href="/" className="logo">Axiom</a>
    </div></div>
    <main><div className="card">
      <div className="card-logo"><div className="card-logo-mark">S.</div></div>
      {notice && <div className={success ? 'alert alert-ok show' : 'alert alert-err show'} role={success ? 'status' : 'alert'}>
        <NoticeIcon success={success} /><span>{notice.text}</span>
      </div>}
      <h1>{login ? 'Welcome back' : 'Create your account'}</h1>
      <p className="card-sub">{login ? "Let's continue your learning journey." : 'Start learning smarter today.'}</p>
      <GoogleLink />
      <div className="divider"><div className="div-line" /><span className="div-txt">or continue with</span><div className="div-line" /></div>
      <form id={login ? 'loginForm' : 'registerForm'} noValidate onSubmit={submit}>
        {login ? <Field>
          <input type="text" name="identifier" id="identifier" aria-label="Email or username" placeholder="Enter your email" autoComplete="username" />
        </Field> : <>
          <div className="two-col">
            <Field><input type="text" name="full_name" id="full_name" aria-label="Full name" placeholder="Full name" autoComplete="name" /></Field>
            <Field><input type="text" name="username" id="username" aria-label="Username" placeholder="Username" autoComplete="username" /></Field>
          </div>
          <Field><input type="email" name="email" id="email" aria-label="Email" placeholder="Enter your email" autoComplete="email" /></Field>
        </>}
        <PasswordField register={!login} />
        {login && <div className="forgot-row"><a href="#" className="forgot-link">Forgot password?</a></div>}
        <button type="submit" className={busy ? 'submit-btn loading' : 'submit-btn'} disabled={busy}>
          <span className="btn-text">{login ? 'Sign In' : 'Create account'}</span><div className="btn-spinner" />
        </button>
      </form>
      {!login && <p className="terms">By signing up you agree to our <a href="#">Terms of Service</a> and <a href="#">Privacy Policy</a>.</p>}
      <p className="switch-txt">{login ? <>Don't have an account? <a href="/register">Sign up</a></> :
        <>Already have an account? <a href="/login">Sign in</a></>}</p>
    </div></main>
  </>;
}

const root = document.getElementById('auth-root');
if (root) createRoot(root).render(<AuthPage mode={root.dataset.mode === 'register' ? 'register' : 'login'} />);
