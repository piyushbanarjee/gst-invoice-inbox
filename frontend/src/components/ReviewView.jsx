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

function toLineItemState(items) {
  return (items || []).map((li) => ({
    id: li.id ?? null,
    description: li.description ?? '',
    hsn_sac: li.hsn_sac ?? '',
    quantity: li.quantity ?? '1.00',
    unit_price: li.unit_price ?? '0.00',
    taxable_amount: li.taxable_amount ?? '0.00',
    gst_rate: li.gst_rate ?? '18.00',
    line_total: li.line_total ?? '0.00',
  }));
}

export default function ReviewView({ invoiceId, onBack, onChanged }) {
  const [detail, setDetail] = useState(null);
  const [form, setForm] = useState({});
  const [itemsForm, setItemsForm] = useState([]);
  const [previewUrl, setPreviewUrl] = useState('');
  const [activeTab, setActiveTab] = useState('review');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [posOverrideReason, setPosOverrideReason] = useState('');
  const [confirmNoLineItems, setConfirmNoLineItems] = useState(false);

  const LINE_ITEM_KEYS = [
    'description',
    'hsn_sac',
    'quantity',
    'unit_price',
    'taxable_amount',
    'gst_rate',
    'line_total',
  ];

  function hasUnsavedChanges() {
    if (!detail) return false;
    const savedForm = toFormState(detail.invoice);
    if (
      EDITABLE_FIELDS.some(
        (f) =>
          String(form[f.key] ?? '') !== String(savedForm[f.key] ?? '')
      )
    ) {
      return true;
    }
    const savedItems = toLineItemState(detail.line_items);
    if (savedItems.length !== itemsForm.length) return true;
    return savedItems.some((saved, idx) =>
      LINE_ITEM_KEYS.some(
        (key) =>
          String(saved[key] ?? '') !== String(itemsForm[idx][key] ?? '')
      )
    );
  }

  async function loadDetail() {
    setLoading(true);
    setError('');
    try {
      const data = await apiJson(`/api/invoices/${invoiceId}`);
      setDetail(data);
      setForm(toFormState(data.invoice));
      setItemsForm(toLineItemState(data.line_items));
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
      setItemsForm(toLineItemState(updated.line_items));
      setNotice('Saved changes and re-ran GST validation.');
      onChanged?.();
    } catch (err) {
      setError(err.message || 'Save failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveLineItems(e) {
    e.preventDefault();
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload = {
        line_items: itemsForm.map((li) => ({
          id: li.id,
          description: li.description.trim(),
          hsn_sac: li.hsn_sac.trim() || null,
          quantity: String(li.quantity ?? '').trim(),
          unit_price: String(li.unit_price ?? '').trim(),
          taxable_amount: String(li.taxable_amount ?? '').trim(),
          gst_rate: String(li.gst_rate ?? '').trim(),
          line_total: String(li.line_total ?? '').trim(),
        })),
      };
      const updated = await apiJson(`/api/invoices/${invoiceId}`, {
        method: 'PATCH',
        body: JSON.stringify(payload),
      });
      setDetail(updated);
      setForm(toFormState(updated.invoice));
      setItemsForm(toLineItemState(updated.line_items));
      setNotice('Saved line items and re-ran validation.');
      onChanged?.();
    } catch (err) {
      setError(err.message || 'Failed to save line items.');
    } finally {
      setBusy(false);
    }
  }

  function updateItemRow(idx, key, val) {
    setItemsForm((prev) =>
      prev.map((row, i) => (i === idx ? { ...row, [key]: val } : row))
    );
  }

  function addItemRow() {
    setItemsForm((prev) => [
      ...prev,
      {
        id: null,
        description: '',
        hsn_sac: '',
        quantity: '1.00',
        unit_price: '0.00',
        taxable_amount: '0.00',
        gst_rate: '18.00',
        line_total: '0.00',
      },
    ]);
  }

  function removeItemRow(idx) {
    setItemsForm((prev) => prev.filter((_, i) => i !== idx));
  }

  async function handleDecision(action) {
    if (action === 'approve' && hasUnsavedChanges()) {
      setNotice('');
      setError(
        'You have unsaved changes. Click "Save & Re-validate" (or save line items) before approving.'
      );
      return;
    }
    const verb = action === 'approve' ? 'Approve' : 'Reject';
    if (!window.confirm(`${verb} this invoice?`)) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const options = { method: 'POST' };
      if (action === 'approve') {
        options.body = JSON.stringify({
          pos_override_reason: posOverrideReason.trim() || null,
          confirm_no_line_items: confirmNoLineItems,
        });
      }
      const updated = await apiJson(`/api/invoices/${invoiceId}/${action}`, options);
      setDetail(updated);
      setPosOverrideReason('');
      setConfirmNoLineItems(false);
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
  const hasPosWarning = failedRules.some((r) => r.rule_code === 'POS_MISMATCH');
  const needsNoItemsConfirm = lineItems.length === 0;
  const unsavedChanges = hasUnsavedChanges();
  const isPdf = doc.mime_type === 'application/pdf';
  const isReviewed = doc.status === 'approved' || doc.status === 'rejected';

  async function handleReopen() {
    const reason = window.prompt('Reason for reopening this invoice:');
    if (!reason?.trim()) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const updated = await apiJson(`/api/invoices/${invoiceId}/reopen`, { method: 'POST', body: JSON.stringify({ reason: reason.trim() }) });
      setDetail(updated); setNotice('Invoice reopened for correction.'); onChanged?.();
    } catch (err) { setError(err.message || 'Failed to reopen invoice.'); }
    finally { setBusy(false); }
  }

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
          {isReviewed && <button className="btn" disabled={busy} onClick={handleReopen}>Reopen for Correction</button>}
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
      {!isReviewed && unsavedChanges && (
        <div className="alert alert-warn">
          You have unsaved changes. Save and re-validate before approving this invoice.
        </div>
      )}

      {!isReviewed && (hasPosWarning || needsNoItemsConfirm) && (
        <div className="alert alert-warn" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {hasPosWarning && (
            <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <strong>POS Mismatch Override Reason (required to approve):</strong>
              <input
                type="text"
                placeholder="e.g. Valid bill-to / ship-to interstate delivery"
                value={posOverrideReason}
                onChange={(e) => setPosOverrideReason(e.target.value)}
                style={{ padding: '6px 8px', borderRadius: 6, border: '1px solid var(--warn-border)' }}
              />
            </label>
          )}
          {needsNoItemsConfirm && (
            <label style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <input
                type="checkbox"
                checked={confirmNoLineItems}
                onChange={(e) => setConfirmNoLineItems(e.target.checked)}
              />
              <span>I confirm this invoice intentionally has 0 line items.</span>
            </label>
          )}
        </div>
      )}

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
                        disabled={isReviewed}
                        onChange={(e) => setForm((prev) => ({ ...prev, [f.key]: e.target.value }))}
                      />
                    </div>
                  ))}
                </div>

                <div className="action-row">
                  <button className="btn btn-primary" type="submit" disabled={busy || isReviewed}>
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
            <form onSubmit={handleSaveLineItems}>
              {itemsForm.length === 0 ? (
                <p className="muted">No line items yet. Add a row below.</p>
              ) : (
                <div style={{ overflowX: 'auto' }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Description</th>
                        <th>HSN</th>
                        <th className="num">Qty</th>
                        <th className="num">Rate</th>
                        <th className="num">Taxable</th>
                        <th className="num">GST %</th>
                        <th className="num">Total</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {itemsForm.map((li, idx) => (
                        <tr key={li.id ?? `new-${idx}`}>
                          <td>
                            <input
                              type="text"
                              required
                              value={li.description}
                              disabled={isReviewed} onChange={(e) => updateItemRow(idx, 'description', e.target.value)}
                              style={{ width: '100%', minWidth: 120, padding: '4px 6px' }}
                            />
                          </td>
                          <td>
                            <input
                              type="text"
                              value={li.hsn_sac} disabled={isReviewed}
                              onChange={(e) => updateItemRow(idx, 'hsn_sac', e.target.value)}
                              style={{ width: 64, padding: '4px 6px' }}
                            />
                          </td>
                          <td>
                            <input
                              type="number"
                              step="0.01"
                              required disabled={isReviewed}
                              value={li.quantity}
                              onChange={(e) => updateItemRow(idx, 'quantity', e.target.value)}
                              style={{ width: 62, padding: '4px 6px', textAlign: 'right' }}
                            />
                          </td>
                          <td>
                            <input
                              type="number"
                              step="0.01"
                              required disabled={isReviewed}
                              value={li.unit_price}
                              onChange={(e) => updateItemRow(idx, 'unit_price', e.target.value)}
                              style={{ width: 76, padding: '4px 6px', textAlign: 'right' }}
                            />
                          </td>
                          <td>
                            <input
                              type="number"
                              step="0.01"
                              required disabled={isReviewed}
                              value={li.taxable_amount}
                              onChange={(e) => updateItemRow(idx, 'taxable_amount', e.target.value)}
                              style={{ width: 82, padding: '4px 6px', textAlign: 'right' }}
                            />
                          </td>
                          <td>
                            <input
                              type="number"
                              step="0.01"
                              required disabled={isReviewed}
                              value={li.gst_rate}
                              onChange={(e) => updateItemRow(idx, 'gst_rate', e.target.value)}
                              style={{ width: 58, padding: '4px 6px', textAlign: 'right' }}
                            />
                          </td>
                          <td>
                            <input
                              type="number"
                              step="0.01"
                              required disabled={isReviewed}
                              value={li.line_total}
                              onChange={(e) => updateItemRow(idx, 'line_total', e.target.value)}
                              style={{ width: 84, padding: '4px 6px', textAlign: 'right' }}
                            />
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn"
                              disabled={isReviewed}
                              onClick={() => removeItemRow(idx)}
                              style={{ padding: '4px 8px' }}
                            >
                              &times;
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <div className="action-row">
                <button type="button" className="btn" disabled={isReviewed} onClick={addItemRow}>
                  + Add Line Item
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy || isReviewed}>
                  {busy ? 'Saving…' : 'Save Line Items & Re-validate'}
                </button>
              </div>
            </form>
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
