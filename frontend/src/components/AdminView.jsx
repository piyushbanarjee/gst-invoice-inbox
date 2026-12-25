import React, { useEffect, useState } from 'react';
import { apiJson } from '../api.js';

export default function AdminView({ clients, selectedClientId, onClientsChanged, currentUser }) {
  const [users, setUsers] = useState([]);
  const [memberships, setMemberships] = useState([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [newClient, setNewClient] = useState({ name: '', gstin: '' });
  const [newFy, setNewFy] = useState({
    client_id: selectedClientId || '',
    label: '2027-28',
    start_date: '2027-04-01',
    end_date: '2028-03-31',
  });
  const [newUser, setNewUser] = useState({
    email: '',
    full_name: '',
    password: '',
    role: 'staff',
  });
  const [assign, setAssign] = useState({
    client_id: selectedClientId || '',
    user_id: '',
  });

  useEffect(() => {
    if (selectedClientId) {
      setNewFy((p) => ({ ...p, client_id: String(selectedClientId) }));
      setAssign((p) => ({ ...p, client_id: String(selectedClientId) }));
    }
  }, [selectedClientId]);

  async function loadUsers() {
    const list = await apiJson('/api/users');
    setUsers(list);
    if (!assign.user_id && list.length > 0) {
      const firstStaff = list.find((u) => u.role === 'staff') || list[0];
      setAssign((p) => ({ ...p, user_id: String(firstStaff.id) }));
    }
  }

  async function loadMemberships(cid) {
    if (!cid) {
      setMemberships([]);
      return;
    }
    const list = await apiJson(`/api/clients/${cid}/memberships`);
    setMemberships(list);
  }

  useEffect(() => {
    loadUsers().catch((err) => setError(err.message));
  }, []);

  useEffect(() => {
    if (assign.client_id) {
      loadMemberships(assign.client_id).catch((err) => setError(err.message));
    }
  }, [assign.client_id]);

  async function handleCreateClient(e) {
    e.preventDefault();
    setError('');
    setNotice('');
    try {
      const created = await apiJson('/api/clients', {
        method: 'POST',
        body: JSON.stringify({
          name: newClient.name.trim(),
          gstin: newClient.gstin.trim().toUpperCase(),
        }),
      });
      setNewClient({ name: '', gstin: '' });
      setNotice(`Created client "${created.name}" (${created.gstin}).`);
      await onClientsChanged?.(created.id);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleCreateFy(e) {
    e.preventDefault();
    setError('');
    setNotice('');
    try {
      const cid = Number(newFy.client_id);
      const created = await apiJson(`/api/clients/${cid}/financial-years`, {
        method: 'POST',
        body: JSON.stringify({
          label: newFy.label.trim(),
          start_date: newFy.start_date,
          end_date: newFy.end_date,
        }),
      });
      setNotice(`Added FY ${created.label} for client #${cid}.`);
      await onClientsChanged?.(cid);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleCreateUser(e) {
    e.preventDefault();
    setError('');
    setNotice('');
    try {
      const created = await apiJson('/api/users', {
        method: 'POST',
        body: JSON.stringify(newUser),
      });
      setNewUser({ email: '', full_name: '', password: '', role: 'staff' });
      setNotice(`Created user "${created.email}" (${created.role}).`);
      await loadUsers();
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleToggleActive(user) {
    const nextActive = !user.is_active;
    if (
      !nextActive &&
      !window.confirm(`Deactivate ${user.full_name} (${user.email})? They will no longer be able to sign in.`)
    ) {
      return;
    }
    setError('');
    setNotice('');
    try {
      await apiJson(`/api/users/${user.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ is_active: nextActive }),
      });
      setNotice(`${user.email} ${nextActive ? 'reactivated' : 'deactivated'}.`);
      await loadUsers();
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleResetPassword(user) {
    const newPassword = window.prompt(
      `New temporary password for ${user.email} (min 10 chars, max 72 bytes):`
    );
    if (newPassword == null) return;
    if (newPassword.length < 10) {
      setError('Temporary password must be at least 10 characters.');
      return;
    }
    setError('');
    setNotice('');
    try {
      await apiJson(`/api/users/${user.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ password: newPassword }),
      });
      setNotice(`Password reset for ${user.email}; they must change it on next sign-in.`);
      await loadUsers();
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleAssign(e) {
    e.preventDefault();
    setError('');
    setNotice('');
    try {
      const cid = Number(assign.client_id);
      const uid = Number(assign.user_id);
      await apiJson(`/api/clients/${cid}/memberships`, {
        method: 'POST',
        body: JSON.stringify({ user_id: uid }),
      });
      setNotice('Assigned staff user to client.');
      await loadMemberships(cid);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleUnassign(cid, uid) {
    setError('');
    setNotice('');
    try {
      await apiJson(`/api/clients/${cid}/memberships/${uid}`, {
        method: 'DELETE',
      });
      setNotice('Removed staff assignment.');
      await loadMemberships(cid);
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {error && <div className="alert alert-error">{error}</div>}
      {notice && <div className="alert alert-ok">{notice}</div>}

      <div className="split-pane" style={{ gridTemplateColumns: '1fr 1fr' }}>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Create Client</h3>
          <form onSubmit={handleCreateClient}>
            <div className="field">
              <label htmlFor="adm-client-name">Client Name</label>
              <input
                id="adm-client-name"
                required
                value={newClient.name}
                onChange={(e) => setNewClient((p) => ({ ...p, name: e.target.value }))}
                placeholder="e.g. Client C - Sunrise Traders"
              />
            </div>
            <div className="field">
              <label htmlFor="adm-client-gstin">Client GSTIN (15 chars, valid Mod-36)</label>
              <input
                id="adm-client-gstin"
                required
                minLength={15}
                maxLength={15}
                value={newClient.gstin}
                onChange={(e) =>
                  setNewClient((p) => ({ ...p, gstin: e.target.value.toUpperCase() }))
                }
                placeholder="27AAECS1122A1Z3"
              />
            </div>
            <button className="btn btn-primary" type="submit">
              Add Client
            </button>
          </form>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Add Financial Year</h3>
          <form onSubmit={handleCreateFy}>
            <div className="field">
              <label htmlFor="adm-fy-client">Client</label>
              <select
                id="adm-fy-client"
                required
                value={newFy.client_id}
                onChange={(e) => setNewFy((p) => ({ ...p, client_id: e.target.value }))}
                style={{ padding: 8, borderRadius: 6, border: '1px solid var(--border)' }}
              >
                <option value="">Select client…</option>
                {clients.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="adm-fy-label">Label</label>
                <input
                  id="adm-fy-label"
                  required
                  value={newFy.label}
                  onChange={(e) => setNewFy((p) => ({ ...p, label: e.target.value }))}
                />
              </div>
              <div className="field">
                <label htmlFor="adm-fy-start">Start Date</label>
                <input
                  id="adm-fy-start"
                  type="date"
                  required
                  value={newFy.start_date}
                  onChange={(e) => setNewFy((p) => ({ ...p, start_date: e.target.value }))}
                />
              </div>
              <div className="field">
                <label htmlFor="adm-fy-end">End Date</label>
                <input
                  id="adm-fy-end"
                  type="date"
                  required
                  value={newFy.end_date}
                  onChange={(e) => setNewFy((p) => ({ ...p, end_date: e.target.value }))}
                />
              </div>
            </div>
            <button className="btn btn-primary" type="submit">
              Add Financial Year
            </button>
          </form>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Create Staff User</h3>
          <form onSubmit={handleCreateUser}>
            <div className="field">
              <label htmlFor="adm-user-name">Full Name</label>
              <input
                id="adm-user-name"
                required
                value={newUser.full_name}
                onChange={(e) => setNewUser((p) => ({ ...p, full_name: e.target.value }))}
              />
            </div>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="adm-user-email">Email</label>
                <input
                  id="adm-user-email"
                  type="email"
                  required
                  value={newUser.email}
                  onChange={(e) => setNewUser((p) => ({ ...p, email: e.target.value }))}
                />
              </div>
              <div className="field">
                <label htmlFor="adm-user-pass">Password (min 10 chars)</label>
                <input
                  id="adm-user-pass"
                  type="password"
                  required
                  minLength={10}
                  value={newUser.password}
                  onChange={(e) => setNewUser((p) => ({ ...p, password: e.target.value }))}
                />
              </div>
            </div>
            <div className="field">
              <label htmlFor="adm-user-role">Role</label>
              <select
                id="adm-user-role"
                value={newUser.role}
                onChange={(e) => setNewUser((p) => ({ ...p, role: e.target.value }))}
                style={{ padding: 8, borderRadius: 6, border: '1px solid var(--border)' }}
              >
                <option value="staff">Staff</option>
                <option value="admin">Admin</option>
              </select>
            </div>
            <button className="btn btn-primary" type="submit">
              Create User
            </button>
          </form>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Assign Staff to Client</h3>
          <form onSubmit={handleAssign} style={{ marginBottom: 14 }}>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="adm-mem-client">Client</label>
                <select
                  id="adm-mem-client"
                  required
                  value={assign.client_id}
                  onChange={(e) => setAssign((p) => ({ ...p, client_id: e.target.value }))}
                  style={{ padding: 8, borderRadius: 6, border: '1px solid var(--border)' }}
                >
                  <option value="">Select client…</option>
                  {clients.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="adm-mem-user">User</label>
                <select
                  id="adm-mem-user"
                  required
                  value={assign.user_id}
                  onChange={(e) => setAssign((p) => ({ ...p, user_id: e.target.value }))}
                  style={{ padding: 8, borderRadius: 6, border: '1px solid var(--border)' }}
                >
                  <option value="">Select user…</option>
                  {users.map((u) => (
                    <option key={u.id} value={u.id}>
                      {u.full_name} ({u.role})
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <button className="btn btn-primary" type="submit">
              Assign
            </button>
          </form>

          {memberships.length === 0 ? (
            <p className="muted" style={{ marginBottom: 0 }}>
              No explicit staff memberships for this client (admins still have access).
            </p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Email</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {memberships.map((m) => (
                  <tr key={m.id}>
                    <td>{m.user_full_name}</td>
                    <td>{m.user_email}</td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        className="btn"
                        type="button"
                        onClick={() => handleUnassign(m.client_id, m.user_id)}
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Manage Staff &amp; Admin Users</h3>
        {users.length === 0 ? (
          <p className="muted">No users found.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Email</th>
                <th>Role</th>
                <th>Status</th>
                <th style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => {
                const isSelf = currentUser?.id === u.id;
                const deactivateDisabled = isSelf && u.is_active;
                return (
                <tr key={u.id}>
                  <td>{u.full_name}</td>
                  <td>{u.email}</td>
                  <td>{u.role}</td>
                  <td>
                    {u.is_active ? 'Active' : 'Inactive'}
                    {isSelf ? ' (you)' : ''}
                  </td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    <button
                      className={`btn ${u.is_active ? 'btn-danger' : 'btn-ok'}`}
                      type="button"
                      disabled={deactivateDisabled}
                      title={
                        deactivateDisabled
                          ? 'You cannot deactivate your own account.'
                          : undefined
                      }
                      onClick={() => handleToggleActive(u)}
                    >
                      {u.is_active
                        ? deactivateDisabled
                          ? 'Deactivate (current user)'
                          : 'Deactivate'
                        : 'Activate'}
                    </button>{' '}
                    <button
                      className="btn"
                      type="button"
                      onClick={() => handleResetPassword(u)}
                    >
                      Reset Password
                    </button>
                  </td>
                </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
