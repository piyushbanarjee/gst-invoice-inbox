import React, { useState } from 'react';
import { apiJson } from '../api.js';

export default function ChangePasswordView({ user, onChanged, onLogout }) {
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setError('');
    if (newPassword.length < 10) {
      setError('New password must be at least 10 characters.');
      return;
    }
    if (newPassword !== confirmPassword) {
      setError('New passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      const updated = await apiJson('/api/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      onChanged(updated);
    } catch (err) {
      setError(err.message || 'Password change failed.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-shell">
      <div className="login-card">
        <h1>Change Password Required</h1>
        <p className="subtitle">
          Signed in as <strong>{user.email}</strong>. Please set a new password (min 10 characters) before continuing.
        </p>

        {error && <div className="alert alert-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="field">
            <label htmlFor="cp-current">Current Password</label>
            <input
              id="cp-current"
              type="password"
              required
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="cp-new">New Password (min 10 chars)</label>
            <input
              id="cp-new"
              type="password"
              required
              minLength={10}
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="cp-confirm">Confirm New Password</label>
            <input
              id="cp-confirm"
              type="password"
              required
              minLength={10}
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
          </div>
          <div className="action-row">
            <button className="btn btn-primary" type="submit" disabled={busy}>
              {busy ? 'Updating…' : 'Update Password'}
            </button>
            <button className="btn" type="button" onClick={onLogout}>
              Sign Out
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
