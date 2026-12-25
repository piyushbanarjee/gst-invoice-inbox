import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiJson, getStoredToken, setStoredToken } from './api.js';
import AdminView from './components/AdminView.jsx';
import ChangePasswordView from './components/ChangePasswordView.jsx';
import ExportsView from './components/ExportsView.jsx';
import LoginView from './components/LoginView.jsx';
import ReviewView from './components/ReviewView.jsx';

function formatMoney(val) {
  if (val == null) return '-';
  return `Rs. ${Number(val).toLocaleString('en-IN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

export default function App() {
  const [user, setUser] = useState(null);
  const [authChecking, setAuthChecking] = useState(true);

  const [clients, setClients] = useState([]);
  const [clientId, setClientId] = useState(null);
  const [financialYears, setFinancialYears] = useState([]);
  const [fyId, setFyId] = useState(null);

  const [tab, setTab] = useState('dashboard');
  const [statusFilter, setStatusFilter] = useState('');
  const [selectedInvoiceId, setSelectedInvoiceId] = useState(null);

  const [summary, setSummary] = useState(null);
  const [documents, setDocuments] = useState([]);
  const [failedIngestions, setFailedIngestions] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);

  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState('');
  const [dragging, setDragging] = useState(false);
  const [banner, setBanner] = useState(null);
  const fileInputRef = useRef(null);
  const activeClientRef = useRef(null);
  const activeFyRef = useRef(null);
  const refreshSeqRef = useRef(0);
  const uploadSeqRef = useRef(0);
  const viewSeqRef = useRef(0);

  useEffect(() => {
    activeClientRef.current = clientId;
    activeFyRef.current = fyId;
    refreshSeqRef.current += 1;
  }, [clientId, fyId]);

  useEffect(() => {
    const onExpired = () => {
      activeClientRef.current = null;
      activeFyRef.current = null;
      refreshSeqRef.current += 1;
      uploadSeqRef.current += 1;
      viewSeqRef.current += 1;
      setUser(null);
      setClients([]);
      setClientId(null);
      setFinancialYears([]);
      setFyId(null);
      setSelectedInvoiceId(null);
      setSummary(null);
      setDocuments([]);
      setFailedIngestions([]);
      setAuditLogs([]);
      setUploading(false);
      setUploadProgress('');
      setBanner(null);
    };
    window.addEventListener('gst-auth-expired', onExpired);
    return () => window.removeEventListener('gst-auth-expired', onExpired);
  }, []);

  useEffect(() => {
    if (!getStoredToken()) {
      setAuthChecking(false);
      return;
    }
    apiJson('/api/auth/me')
      .then(setUser)
      .catch(() => setStoredToken(null))
      .finally(() => setAuthChecking(false));
  }, []);

  const loadClients = useCallback(
    async (preferClientId) => {
      const list = await apiJson('/api/clients');
      setClients(list);
      if (preferClientId && list.some((c) => c.id === preferClientId)) {
        setClientId(preferClientId);
        const fys = await apiJson(`/api/clients/${preferClientId}/financial-years`);
        setFinancialYears(fys);
        setFyId(fys.length > 0 ? fys[0].id : null);
      } else if (list.length > 0) {
        setClientId((curr) => (list.some((c) => c.id === curr) ? curr : list[0].id));
      }
    },
    []
  );

  useEffect(() => {
    if (!user) return;
    if (user.must_change_password) {
      setBanner(null);
      return;
    }
    loadClients().catch((err) => setBanner({ type: 'error', text: err.message }));
  }, [user, loadClients]);

  useEffect(() => {
    if (!clientId) return undefined;
    let cancelled = false;
    apiJson(`/api/clients/${clientId}/financial-years`)
      .then((list) => {
        if (cancelled || activeClientRef.current !== clientId) return;
        setFinancialYears(list);
        setFyId(list.length > 0 ? list[0].id : null);
      })
      .catch((err) => {
        if (cancelled || activeClientRef.current !== clientId) return;
        setBanner({ type: 'error', text: err.message });
      });
    return () => {
      cancelled = true;
    };
  }, [clientId]);

  const refreshData = useCallback(async () => {
    if (!clientId || !fyId) return;
    const cid = clientId;
    const fid = fyId;
    const seq = ++refreshSeqRef.current;
    try {
      const qs = `client_id=${cid}&financial_year_id=${fid}`;
      const docQs = statusFilter ? `${qs}&status=${statusFilter}` : qs;
      const [sumData, docData, failedData] = await Promise.all([
        apiJson(`/api/dashboard/summary?${qs}`),
        apiJson(`/api/documents?${docQs}`),
        apiJson(`/api/documents/failed?client_id=${cid}`),
      ]);
      if (
        refreshSeqRef.current !== seq ||
        activeClientRef.current !== cid ||
        activeFyRef.current !== fid
      ) {
        return;
      }
      setSummary(sumData);
      setDocuments(docData);
      setFailedIngestions(failedData);
    } catch (err) {
      if (
        refreshSeqRef.current !== seq ||
        activeClientRef.current !== cid ||
        activeFyRef.current !== fid
      ) {
        return;
      }
      setBanner({ type: 'error', text: err.message });
    }
  }, [clientId, fyId, statusFilter]);

  useEffect(() => {
    refreshData();
  }, [refreshData]);

  useEffect(() => {
    if (tab !== 'audit' || !clientId) return undefined;
    let cancelled = false;
    apiJson(`/api/audit-logs?client_id=${clientId}`)
      .then((logs) => {
        if (!cancelled && activeClientRef.current === clientId) setAuditLogs(logs);
      })
      .catch((err) => {
        if (!cancelled && activeClientRef.current === clientId) {
          setBanner({ type: 'error', text: err.message });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [tab, clientId]);

  async function handleUploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (files.length === 0 || !clientId || !fyId) return;
    const uploadClientId = clientId;
    const uploadFyId = fyId;
    const uploadToken = ++uploadSeqRef.current;
    const viewToken = viewSeqRef.current;
    const isCurrentUpload = () => uploadSeqRef.current === uploadToken;
    const isStillActive = () =>
      isCurrentUpload() &&
      activeClientRef.current === uploadClientId &&
      activeFyRef.current === uploadFyId;
    const showBanner = (nextBanner) => {
      if (isStillActive() && viewSeqRef.current === viewToken) {
        setBanner(nextBanner);
      }
    };
    setUploading(true);
    setUploadProgress(`0 / ${files.length}`);
    setBanner(null);
    let uploadedCount = 0;
    const failures = [];
    try {
      for (let i = 0; i < files.length; i += 1) {
        if (!isStillActive()) break;
        const file = files[i];
        setUploadProgress(`${i + 1} / ${files.length}: ${file.name}`);
        const fd = new FormData();
        fd.append('file', file);
        fd.append('client_id', String(uploadClientId));
        fd.append('financial_year_id', String(uploadFyId));
        try {
          const res = await apiJson('/api/documents/upload', { method: 'POST', body: fd });
          if (!isStillActive()) break;
          uploadedCount += 1;
          if (files.length === 1) {
            showBanner({
              type: res.document.status === 'needs_review' ? 'warn' : 'ok',
              text: `Uploaded ${res.document.original_filename} — status: ${res.document.status.replace('_', ' ')}.`,
            });
          }
        } catch (err) {
          if (!isStillActive()) break;
          failures.push(`${file.name}: ${err.message || 'Upload failed.'}`);
        }
      }
      if (!isStillActive()) return;
      if (files.length > 1) {
        const failNote = failures.length > 0 ? ` — ${failures.length} failed: ${failures.join('; ')}` : '';
        showBanner({
          type: failures.length > 0 ? 'warn' : 'ok',
          text: `Uploaded ${uploadedCount} of ${files.length} invoice(s)${failNote}.`,
        });
      }
      await refreshData();
    } catch (err) {
      showBanner({ type: 'error', text: err.message || 'Upload failed.' });
    } finally {
      if (isCurrentUpload()) {
        setUploading(false);
        setUploadProgress('');
        if (fileInputRef.current) fileInputRef.current.value = '';
      }
    }
  }

  function invalidateClientContext() {
    activeFyRef.current = null;
    refreshSeqRef.current += 1;
    uploadSeqRef.current += 1;
    setUploading(false);
    setUploadProgress('');
    if (fileInputRef.current) fileInputRef.current.value = '';
  }

  function switchTab(nextTab) {
    viewSeqRef.current += 1;
    setBanner(null);
    setSelectedInvoiceId(null);
    setTab(nextTab);
  }

  function openInvoice(invoiceId) {
    viewSeqRef.current += 1;
    setBanner(null);
    setSelectedInvoiceId(invoiceId);
  }

  function closeInvoice() {
    viewSeqRef.current += 1;
    setBanner(null);
    setSelectedInvoiceId(null);
    refreshData();
  }

  function handleLogout() {
    setStoredToken(null);
    setUser(null);
    setClients([]);
    setClientId(null);
    setFinancialYears([]);
    setFyId(null);
    setSelectedInvoiceId(null);
    setSummary(null);
    setDocuments([]);
    setFailedIngestions([]);
    setAuditLogs([]);
    setTab('dashboard');
    setBanner(null);
    setUploading(false);
    setUploadProgress('');
    activeClientRef.current = null;
    activeFyRef.current = null;
    refreshSeqRef.current += 1;
    uploadSeqRef.current += 1;
    viewSeqRef.current += 1;
  }

  if (authChecking) {
    return (
      <div className="login-shell">
        <span className="muted">Loading…</span>
      </div>
    );
  }

  if (!user) {
    return (
      <LoginView
        onLogin={(nextUser) => {
          setBanner(null);
          setUser(nextUser);
        }}
      />
    );
  }

  if (user.must_change_password) {
    return (
      <ChangePasswordView
        user={user}
        onChanged={(updated) => {
          setBanner(null);
          setUser(updated);
        }}
        onLogout={handleLogout}
      />
    );
  }

  return (
    <div>
      <header className="topbar">
        <div className="brand">
          <span>GST Invoice Inbox</span>
          <span className="brand-tag">{user.role.toUpperCase()}</span>
        </div>

        <div className="topbar-controls">
          <select
            aria-label="Select Client"
            value={clientId ?? ''}
            onChange={(e) => {
              const nextClientId = Number(e.target.value);
              activeClientRef.current = nextClientId;
              activeFyRef.current = null;
              invalidateClientContext();
              setClientId(nextClientId);
              setFinancialYears([]);
              setFyId(null);
              setSelectedInvoiceId(null);
              setSummary(null);
              setDocuments([]);
              setFailedIngestions([]);
              setAuditLogs([]);
              setBanner(null);
              viewSeqRef.current += 1;
            }}
          >
            {clients.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>

          <select
            aria-label="Select Financial Year"
            value={fyId ?? ''}
            onChange={(e) => {
              const nextFyId = Number(e.target.value);
              invalidateClientContext();
              activeFyRef.current = nextFyId;
              setFyId(nextFyId);
              setSelectedInvoiceId(null);
              setSummary(null);
              setDocuments([]);
              setFailedIngestions([]);
              setAuditLogs([]);
              setBanner(null);
              viewSeqRef.current += 1;
            }}
          >
            {financialYears.map((fy) => (
              <option key={fy.id} value={fy.id}>
                FY {fy.label}
              </option>
            ))}
          </select>

          <span className="user-pill">{user.full_name}</span>
          <button className="btn btn-ghost" onClick={handleLogout}>
            Sign Out
          </button>
        </div>
      </header>

      <nav className="nav-bar">
        <button
          className={`nav-tab ${tab === 'dashboard' && !selectedInvoiceId ? 'active' : ''}`}
          onClick={() => switchTab('dashboard')}
        >
          Dashboard &amp; Queue
        </button>
        <button
          className={`nav-tab ${tab === 'exports' && !selectedInvoiceId ? 'active' : ''}`}
          onClick={() => switchTab('exports')}
        >
          Exports &amp; Register
        </button>
        <button
          className={`nav-tab ${tab === 'audit' && !selectedInvoiceId ? 'active' : ''}`}
          onClick={() => switchTab('audit')}
        >
          Audit Log
        </button>
        {user.role === 'admin' && (
          <button
            className={`nav-tab ${tab === 'admin' && !selectedInvoiceId ? 'active' : ''}`}
            onClick={() => switchTab('admin')}
          >
            Admin
          </button>
        )}
      </nav>

      <main className="main-container">
        {banner && (
          <div className={`alert alert-${banner.type === 'warn' ? 'warn' : banner.type === 'ok' ? 'ok' : 'error'}`}>
            {banner.text}
          </div>
        )}

        {selectedInvoiceId ? (
          <ReviewView
            invoiceId={selectedInvoiceId}
            onBack={closeInvoice}
            onChanged={refreshData}
          />
        ) : tab === 'admin' && user.role === 'admin' ? (
          <AdminView
            clients={clients}
            selectedClientId={clientId}
            onClientsChanged={loadClients}
            currentUser={user}
          />
        ) : tab === 'exports' ? (
          <ExportsView clientId={clientId} financialYearId={fyId} />
        ) : tab === 'audit' ? (
          <div className="card">
            <h3 style={{ marginTop: 0 }}>Client Audit Log</h3>
            {auditLogs.length === 0 ? (
              <p className="muted">No audit entries found.</p>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>Timestamp</th>
                    <th>User</th>
                    <th>Invoice ID</th>
                    <th>Action</th>
                    <th>Field</th>
                    <th>Old Value</th>
                    <th>New Value</th>
                  </tr>
                </thead>
                <tbody>
                  {auditLogs.map((log) => (
                    <tr key={log.id}>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        {new Date(log.timestamp).toLocaleString()}
                      </td>
                      <td>{log.user_name || '-'}</td>
                      <td>{log.invoice_id || '-'}</td>
                      <td>{log.action}</td>
                      <td>{log.field_name || '-'}</td>
                      <td>{log.old_value ?? '—'}</td>
                      <td>{log.new_value ?? '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        ) : (
          <div>
            <div className="stats-grid">
              <button
                className="stat-card"
                onClick={() => setStatusFilter('')}
              >
                <div className="stat-label">Total</div>
                <div className="stat-value">{summary?.total ?? 0}</div>
              </button>
              <button
                className="stat-card needs-review"
                onClick={() => setStatusFilter('needs_review')}
              >
                <div className="stat-label">Needs Review</div>
                <div className="stat-value">{summary?.needs_review ?? 0}</div>
              </button>
              <button
                className="stat-card extracted"
                onClick={() => setStatusFilter('extracted')}
              >
                <div className="stat-label">Extracted</div>
                <div className="stat-value">{summary?.extracted ?? 0}</div>
              </button>
              <button
                className="stat-card approved"
                onClick={() => setStatusFilter('approved')}
              >
                <div className="stat-label">Approved</div>
                <div className="stat-value">{summary?.approved ?? 0}</div>
              </button>
              <button
                className="stat-card rejected"
                onClick={() => setStatusFilter('rejected')}
              >
                <div className="stat-label">Rejected</div>
                <div className="stat-value">{summary?.rejected ?? 0}</div>
              </button>
            </div>

            <div
              className={`dropzone ${dragging ? 'dragging' : ''}`}
              onClick={() => fileInputRef.current?.click()}
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                handleUploadFiles(e.dataTransfer.files);
              }}
            >
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".pdf,.png,.jpg,.jpeg"
                style={{ display: 'none' }}
                onChange={(e) => handleUploadFiles(e.target.files)}
              />
              {uploading ? (
                <strong>
                  Uploading &amp; extracting invoice(s)… {uploadProgress && `(${uploadProgress})`}
                </strong>
              ) : (
                <>
                  <strong>Drop PDF or PNG invoices here</strong> or click to browse (single or bulk multi-file upload)
                </>
              )}
            </div>

            <div className="card">
              <div className="toolbar">
                <h3 style={{ margin: 0 }}>
                  Review Queue {statusFilter ? `(${statusFilter.replace('_', ' ')})` : ''}
                </h3>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <select
                    aria-label="Filter by status"
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                    style={{
                      padding: '6px 10px',
                      borderRadius: 6,
                      border: '1px solid var(--border)',
                    }}
                  >
                    <option value="">All Statuses</option>
                    <option value="needs_review">Needs Review</option>
                    <option value="extracted">Extracted</option>
                    <option value="approved">Approved</option>
                    <option value="rejected">Rejected</option>
                    <option value="queued">Queued</option>
                  </select>
                  <button className="btn" onClick={refreshData}>
                    Refresh
                  </button>
                </div>
              </div>

              {documents.length === 0 ? (
                <p className="muted">No invoices match the current filter.</p>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>File</th>
                      <th>Supplier</th>
                      <th>Invoice No.</th>
                      <th>Date</th>
                      <th className="num">Total</th>
                      <th>Method</th>
                      <th>Status</th>
                      <th>Issues</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {documents.map((doc) => (
                      <tr key={doc.id}>
                        <td>{doc.original_filename}</td>
                        <td>{doc.supplier_name || '-'}</td>
                        <td>{doc.invoice_number || '-'}</td>
                        <td style={{ whiteSpace: 'nowrap' }}>{doc.invoice_date || '-'}</td>
                        <td className="num">{formatMoney(doc.total_amount)}</td>
                        <td className="muted">{doc.extraction_method || '-'}</td>
                        <td>
                          <span className={`badge badge-${doc.status}`}>
                            {doc.status.replace('_', ' ')}
                          </span>
                        </td>
                        <td>
                          {doc.error_count > 0 ? (
                            <span style={{ color: 'var(--danger)', fontWeight: 600 }}>
                              {doc.error_count} error(s)
                            </span>
                          ) : doc.warning_count > 0 ? (
                            <span style={{ color: 'var(--warn)', fontWeight: 600 }}>
                              {doc.warning_count} warn
                            </span>
                          ) : (
                            <span style={{ color: 'var(--ok)' }}>Clean</span>
                          )}
                        </td>
                        <td>
                          {doc.invoice_id && (
                            <button
                              className="btn"
                              onClick={() => openInvoice(doc.invoice_id)}
                            >
                              Review
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>

            {failedIngestions.length > 0 && (
              <div className="card" style={{ marginTop: 16 }}>
                <div className="toolbar">
                  <h3 style={{ margin: 0, color: 'var(--danger)' }}>
                    Failed Ingestions ({failedIngestions.length})
                  </h3>
                  <span className="muted" style={{ fontSize: 12 }}>
                    Files that failed OCR, file-type checks, or watched-folder ingestion
                  </span>
                </div>
                <table>
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Filename</th>
                      <th>Source</th>
                      <th>Error</th>
                    </tr>
                  </thead>
                  <tbody>
                    {failedIngestions.map((f) => (
                      <tr key={f.id}>
                        <td style={{ whiteSpace: 'nowrap' }}>
                          {new Date(f.created_at).toLocaleString()}
                        </td>
                        <td>{f.filename}</td>
                        <td className="muted">{f.source}</td>
                        <td style={{ color: 'var(--danger)' }}>{f.error_message}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  );
}
