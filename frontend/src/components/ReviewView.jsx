import React, { useEffect, useState } from 'react';
import { apiJson, fetchBlob } from '../api.js';

const EDITABLE_FIELDS = [
  { key: 'supplier_name', label: 'Supplier Name', type: 'text' },
  { key: 'supplier_gstin', label: 'Supplier GSTIN', type: 'text' },
  { key: 'buyer_gstin', label: 'Buyer GSTIN', type: 'text' },
  { key: 'invoice_number', label: 'Invoice Number', type: 'text' },
  { key: 'invoice_date', label: 'Invoice Date', type: 'date' },
  { key: 'place_of_supply', label: 'Place of Supply', type: 'text' },
  { key: 'taxable_value', label: 'Taxable Value (Rs.)', type: 'number' },
  { key: 'cgst_amount', label: 'CGST (Rs.)', type: 'number' },
  { key: 'sgst_amount', label: 'SGST (Rs.)', type: 'number' },
  { key: 'igst_amount', label: 'IGST (Rs.)', type: 'number' },
  { key: 'round_off', label: 'Round Off (Rs.)', type: 'number' },
  { key: 'total_amount', label: 'Total Amount (Rs.)', type: 'number' },
];

function toFormState(inv) {
  const state = {};
  for (const f of EDITABLE_FIELDS) {
    state[f.key] = inv[f.key] ?? '';
  }
  return state;
}

export default function ReviewView({ invoiceId, onBack, onChanged }) {
  const [detail, setDetail] = useState(null);
  const [form, setForm] = useState({});
  const [previewUrl, setPreviewUrl] = useState('');
  const [activeTab, setActiveTab] = useState('review');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function loadDetail() {
    setLoading(true);
    setError('');
    try {
      const data = await apiJson(`/api/invoices/${invoiceId}`);
      setDetail(data);
      setForm(toFormState(data.invoice));
    } catch (err) {
      setError(err.message || 'Failed to load invoice.');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadDetail();
  }, [invoiceId]);

  useEffect(() => {
    if (!detail?.document?.id) return undefined;
    let objectUrl = '';
    let cancelled = false;
    fetchBlob(`/api/documents/${detail.document.id}/file`)
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setPreviewUrl(objectUrl);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || 'Could not load document preview.');
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [detail?.document?.id]);

  async function handleSave(e) {
    e.preventDefault();
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload = {};
      for (const f of EDITABLE_FIELDS) {
        const raw = String(form[f.key] ?? '').trim();
        payload[f.key] = raw === '' ? null : raw;
      }
      const updated = await apiJson(`/api/invoices/${invoiceId}`, {
        method: 'PATCH',
        body: JSON.stringify(payload),
      });
      setDetail(updated);
      setForm(toFormState(updated.invoice));
      setNotice('Saved changes and re-ran GST validation.');
      onChanged?.();
    } catch (err) {
      setError(err.message || 'Save failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleDecision(action) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const updated = await apiJson(`/api/invoices/${invoiceId}/${action}`, {
        method: 'POST',
      });
      setDetail(updated);
      setNotice(`Invoice marked as ${updated.document.status}.`);
      onChanged?.();
    } catch (err) {
      setError(err.message || `Failed to ${action} invoice.`);
    } finally {
      setBusy(false);
    }
  }

  if (loading) {
    return (
      <div className="card">
        <p className="muted">Loading invoice details…</p>
      </div>
    );
  }

  if (!detail) {
    return (
      <div className="card">
        <div className="alert alert-error">{error || 'Invoice not found.'}</div>
        <button className="btn" onClick={onBack}>
          Back to Queue
        </button>
      </div>
    );
  }

  const { invoice, document: doc, line_items: lineItems, validation_results: rules, audit_logs: logs } = detail;
  const failedRules = rules.filter((r) => !r.passed);
  const isPdf = doc.mime_type === 'application/pdf';

  return (
    <div>
      <div className="toolbar">
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <button className="btn" onClick={onBack}>
            &larr; Back to Queue
          </button>
          <strong>{invoice.invoice_number || doc.original_filename}</strong>
          <span className={`badge badge-${doc.status}`}>{doc.status.replace('_', ' ')}</span>
          <span className="muted" style={{ fontSize: 12 }}>
            Method: {doc.extraction_method || 'n/a'}
          </span>
        </div>
        <div className="action-row" style={{ marginTop: 0 }}>
          <button
            className="btn btn-ok"
            disabled={busy || doc.status === 'approved'}
            onClick={() => handleDecision('approve')}
          >
            Approve
          </button>
          <button
            className="btn btn-danger"
            disabled={busy || doc.status === 'rejected'}
            onClick={() => handleDecision('reject')}
          >
            Reject
          </button>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}
      {notice && <div className="alert alert-ok">{notice}</div>}

      <div className="split-pane">
        <div className="preview-box">
          {previewUrl ? (
            isPdf ? (
              <iframe title={doc.original_filename} src={previewUrl} />
            ) : (
              <img src={previewUrl} alt={doc.original_filename} />
            )
          ) : (
            <span className="muted">Loading document preview…</span>
          )}
        </div>

        <div className="card">
          <div className="sub-tabs">
            <button
              className={`btn ${activeTab === 'review' ? 'btn-primary' : ''}`}
              onClick={() => setActiveTab('review')}
            >
              Fields &amp; Validation ({failedRules.length} issues)
            </button>
            <button
              className={`btn ${activeTab === 'items' ? 'btn-primary' : ''}`}
              onClick={() => setActiveTab('items')}
            >
              Line Items ({lineItems.length})
            </button>
            <button
              className={`btn ${activeTab === 'audit' ? 'btn-primary' : ''}`}
              onClick={() => setActiveTab('audit')}
            >
              Audit Trail ({logs.length})
            </button>
          </div>

          {activeTab === 'review' && (
            <div>
              {failedRules.length > 0 ? (
                <div className="rule-list">
                  {failedRules.map((r) => (
                    <div
                      key={r.id}
                      className={`rule-item ${r.severity === 'error' ? 'fail-error' : 'fail-warning'}`}
                    >
                      <strong>{r.rule_code}</strong> ({r.severity}): {r.message}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="alert alert-ok">All GST validation checks passed.</div>
              )}

              <form onSubmit={handleSave}>
                <div className="form-grid">
                  {EDITABLE_FIELDS.map((f) => (
                    <div className="field" key={f.key} style={{ marginBottom: 4 }}>
                      <label htmlFor={`inv-${f.key}`}>{f.label}</label>
                      <input
                        id={`inv-${f.key}`}
                        type={f.type}
                        step={f.type === 'number' ? '0.01' : undefined}
                        value={form[f.key] ?? ''}
                        onChange={(e) => setForm((prev) => ({ ...prev, [f.key]: e.target.value }))}
                      />
                    </div>
                  ))}
                </div>

                <div className="action-row">
                  <button className="btn btn-primary" type="submit" disabled={busy}>
                    {busy ? 'Saving…' : 'Save & Re-validate'}
                  </button>
                </div>
              </form>

              <details style={{ marginTop: 14 }}>
                <summary className="muted" style={{ cursor: 'pointer', fontSize: 12.5 }}>
                  View all {rules.length} validation rules
                </summary>
                <div className="rule-list" style={{ marginTop: 8 }}>
                  {rules.map((r) => (
                    <div
                      key={r.id}
                      className={`rule-item ${
                        r.passed ? 'pass' : r.severity === 'error' ? 'fail-error' : 'fail-warning'
                      }`}
                    >
                      <strong>{r.rule_code}</strong>: {r.message}
                    </div>
                  ))}
                </div>
              </details>
            </div>
          )}

          {activeTab === 'items' && (
            <div>
              {lineItems.length === 0 ? (
                <p className="muted">No line items were extracted for this document.</p>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>Description</th>
                      <th>HSN</th>
                      <th className="num">Qty</th>
                      <th className="num">Rate</th>
                      <th className="num">GST %</th>
                      <th className="num">Total</th>
                    </tr>
                  </thead>
                  <tbody>
                    {lineItems.map((li) => (
                      <tr key={li.id}>
                        <td>{li.description}</td>
                        <td>{li.hsn_sac || '-'}</td>
                        <td className="num">{Number(li.quantity).toFixed(2)}</td>
                        <td className="num">{Number(li.unit_price).toFixed(2)}</td>
                        <td className="num">{Number(li.gst_rate).toFixed(0)}%</td>
                        <td className="num">{Number(li.line_total).toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}

          {activeTab === 'audit' && (
            <div>
              {logs.length === 0 ? (
                <p className="muted">No audit events yet.</p>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>User</th>
                      <th>Action</th>
                      <th>Field</th>
                      <th>Change</th>
                    </tr>
                  </thead>
                  <tbody>
                    {logs.map((log) => (
                      <tr key={log.id}>
                        <td style={{ whiteSpace: 'nowrap' }}>
                          {new Date(log.timestamp).toLocaleString()}
                        </td>
                        <td>{log.user_name || '-'}</td>
                        <td>{log.action}</td>
                        <td>{log.field_name || '-'}</td>
                        <td>
                          {log.old_value ?? '—'} &rarr; <strong>{log.new_value ?? '—'}</strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
