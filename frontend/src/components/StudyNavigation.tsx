import { Clock, House, LayoutDashboard, LogOut, Plus, User } from 'lucide-react';
import { useState } from 'react';
import { mutate } from '../api/client';

const links = [
  { href: '/dashboard', name: 'Dashboard', Icon: LayoutDashboard },
  { href: '/history', name: 'History', Icon: Clock },
  { href: '/profile', name: 'Profile', Icon: User },
  { href: '/', name: 'Home', Icon: House },
];

export type Learner = { name: string; email: string };

export function StudyNavigation({ learner, current }: { learner: Learner; current: string }) {
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState('');

  async function signOut() {
    setSigningOut(true);
    setError('');
    try {
      const response = await mutate('/api/auth/logout', 'POST');
      if (!response.ok) throw new Error('Sign-out failed. Try again.');
      window.location.assign('/');
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Sign-out failed. Try again.');
      setSigningOut(false);
    }
  }

  return (
    <aside className="sidebar">
      <div className="sidebar-header"><a href="/" className="sidebar-logo">Axiom</a></div>
      <a href="/profile" className="sidebar-user">
        <span className="sidebar-avatar" aria-hidden="true">{[...learner.name][0]?.toUpperCase()}</span>
        <span className="sidebar-user-details">
          <span className="sidebar-user-name">{learner.name}</span>
          <span className="sidebar-user-email">{learner.email}</span>
        </span>
      </a>
      <nav className="sidebar-nav" aria-label="Axiom">
        {links.map(({ href, name, Icon }) => (
          <a
            key={href}
            href={href}
            className={current === href ? 'sidebar-link active' : 'sidebar-link'}
            aria-current={current === href ? 'page' : undefined}
          >
            <Icon size={14} aria-hidden="true" />{name}
          </a>
        ))}
        <button className="sidebar-link" type="button" onClick={signOut} disabled={signingOut}>
          <LogOut size={14} aria-hidden="true" />{signingOut ? 'Signing out…' : 'Sign out'}
        </button>
        {error && <p className="history-error" role="alert">{error}</p>}
      </nav>
    </aside>
  );
}

export function StudyTopbar({ title }: { title: string }) {
  return (
    <header className="topbar">
      <span className="topbar-title">{title}</span>
      <div className="tb-gap" />
      <a href="/dashboard" className="tb-btn" aria-label="New space" title="New space">
        <Plus size={16} aria-hidden="true" />
      </a>
    </header>
  );
}
