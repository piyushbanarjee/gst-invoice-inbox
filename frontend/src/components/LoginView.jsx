import React, { useState } from 'react';
import { apiJson, setStoredToken } from '../api.js';

const DEMO_ACCOUNTS = [
  { label: 'Admin (all clients)', email: 'admin@ca-firm.local', password: 'admin123' },
  { label: 'Staff A (Client A only)', email: 'staff.a@ca-firm.local', password: 'staff123' },
  { label: 'Staff B (Client B only)', email: 'staff.b@ca-firm.local', password: 'staff123' },
];

export default function LoginView({ onLogin }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      const data = await apiJson('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      });
      setStoredToken(data.access_token);
      onLogin(data.user);
    } catch (err) {
      setError(err.message || 'Sign-in failed.');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="login-shell">
      <div className="login-card">
        <h1>GST Invoice Inbox</h1>
        <p className="subtitle">Multi-client invoice extraction, validation &amp; review for CA firms</p>

        {error && <div className="alert alert-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="field">
            <label htmlFor="email">Email</label>
            <input
              id="email"
              type="email"
              required
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="password">Password</label>
            <input
              id="password"
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          <button
            className="btn btn-primary"
            type="submit"
            disabled={submitting}
            style={{ width: '100%', padding: '10px 14px', marginTop: 4 }}
          >
            {submitting ? 'Signing in…' : 'Sign In'}
          </button>
        </form>

        {import.meta.env.VITE_ENABLE_DEMO_LOGIN === 'true' && <div className="demo-box">
          <strong>Demo Credentials (click to fill)</strong>
          <div className="demo-creds">
            {DEMO_ACCOUNTS.map((acct) => (
              <button
                key={acct.email}
                type="button"
                className="demo-cred-btn"
                onClick={() => {
                  setEmail(acct.email);
                  setPassword(acct.password);
                }}
              >
                <span>{acct.label}</span>
                <span className="muted">
                  {acct.email} / {acct.password}
                </span>
              </button>
            ))}
          </div>
        </div>}
      </div>
    </div>
  );
}
