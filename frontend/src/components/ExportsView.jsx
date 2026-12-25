import React, { useEffect, useState } from 'react';
import { apiJson, downloadFile } from '../api.js';

function money(val) {
  return Number(val || 0).toLocaleString('en-IN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export default function ExportsView({ clientId, financialYearId }) {
  const [register, setRegister] = useState(null);
  const [lastExport, setLastExport] = useState(null);
  const [error, setError] = useState('');
  const [downloading, setDownloading] = useState('');

  useEffect(() => {
    if (!clientId || !financialYearId) return;
    setError('');
    apiJson(
      `/api/exports/monthly-register?client_id=${clientId}&financial_year_id=${financialYearId}`
    )
      .then(setRegister)
      .catch((err) => setError(err.message || 'Failed to load monthly register.'));
  }, [clientId, financialYearId]);

  async function handleDownload(kind, path, fallback) {
    setDownloading(kind);
    setError('');
    try {
      const meta = await downloadFile(path, fallback);
      setLastExport(meta);
    } catch (err) {
      setError(err.message || 'Download failed.');
    } finally {
      setDownloading('');
    }
  }

  const qs = `client_id=${clientId}&financial_year_id=${financialYearId}`;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div className="card">
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <div>
            <h3 style={{ margin: 0 }}>Export Approved Invoices</h3>
            <p className="muted" style={{ margin: '4px 0 0', fontSize: 13 }}>
              Only invoices with status <strong>approved</strong> are included in exports.
            </p>
          </div>
          <div className="action-row" style={{ marginTop: 0 }}>
            <button
              className="btn btn-primary"
              disabled={!!downloading || !clientId || !financialYearId}
              onClick={() => handleDownload('csv', `/api/exports/csv?${qs}`, 'approved.csv')}
            >
              {downloading === 'csv' ? 'Downloading…' : 'Download CSV'}
            </button>
            <button
              className="btn btn-primary"
              disabled={!!downloading || !clientId || !financialYearId}
              onClick={() =>
                handleDownload('tally', `/api/exports/tally-xml?${qs}`, 'tally_vouchers.xml')
              }
            >
              {downloading === 'tally' ? 'Downloading…' : 'Download Tally XML'}
            </button>
            <button
              className="btn"
              disabled={!!downloading || !clientId || !financialYearId}
              onClick={() =>
                handleDownload(
                  'register',
                  `/api/exports/monthly-register?${qs}&format=csv`,
                  'monthly_register.csv'
                )
              }
            >
              {downloading === 'register' ? 'Downloading…' : 'Register CSV'}
            </button>
          </div>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      {lastExport && (
        <div className={`alert ${lastExport.excludedCount > 0 ? 'alert-warn' : 'alert-ok'}`}>
          Downloaded <strong>{lastExport.filename}</strong> — Approved:{' '}
          <strong>{lastExport.approvedCount}</strong> | Exported:{' '}
          <strong>{lastExport.exportedCount}</strong> | Excluded:{' '}
          <strong>{lastExport.excludedCount}</strong>
          {lastExport.excludedInvoices?.length > 0 && (
            <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
              {lastExport.excludedInvoices.map((ex) => (
                <li key={ex.invoice_id}>
                  <strong>{ex.invoice_number || `Invoice #${ex.invoice_id}`}</strong>
                  {ex.supplier_name ? ` (${ex.supplier_name})` : ''}: {ex.reasons.join(', ')}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {register && (
        <div className="card">
          <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', alignItems: 'center' }}>
            <span>
              <strong>Approved:</strong> {register.approved_count}
            </span>
            <span style={{ color: 'var(--ok)' }}>
              <strong>Exported:</strong> {register.exported_count}
            </span>
            <span style={{ color: register.excluded_count > 0 ? 'var(--warn)' : 'var(--muted)' }}>
              <strong>Excluded:</strong> {register.excluded_count}
            </span>
            <span className="muted" style={{ fontSize: 12 }}>
              (Approved = Exported + Excluded)
            </span>
          </div>

          {register.excluded_invoices?.length > 0 && (
            <div style={{ marginTop: 12 }}>
              <div className="alert alert-warn" style={{ marginBottom: 8 }}>
                {register.excluded_invoices.length} approved invoice(s) were excluded from export due to validation issues:
              </div>
              <table>
                <thead>
                  <tr>
                    <th>Invoice No.</th>
                    <th>Supplier</th>
                    <th className="num">Total</th>
                    <th>Exclusion Reason(s)</th>
                  </tr>
                </thead>
                <tbody>
                  {register.excluded_invoices.map((ex) => (
                    <tr key={ex.invoice_id}>
                      <td>{ex.invoice_number || `#${ex.invoice_id}`}</td>
                      <td>{ex.supplier_name || '-'}</td>
                      <td className="num">Rs. {money(ex.total_amount)}</td>
                      <td style={{ color: 'var(--danger)', fontWeight: 600 }}>
                        {ex.reasons.join(', ')}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Monthly Purchase Register</h3>
        {!register ? (
          <p className="muted">Loading monthly totals…</p>
        ) : register.months.length === 0 ? (
          <p className="muted">No approved invoices yet for this client and financial year.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Month</th>
                <th className="num">Invoices</th>
                <th className="num">Taxable Value</th>
                <th className="num">CGST</th>
                <th className="num">SGST</th>
                <th className="num">IGST</th>
                <th className="num">Round Off</th>
                <th className="num">Total Amount</th>
              </tr>
            </thead>
            <tbody>
              {register.months.map((row) => (
                <tr key={row.month}>
                  <td>{row.month}</td>
                  <td className="num">{row.invoice_count}</td>
                  <td className="num">Rs. {money(row.taxable_value)}</td>
                  <td className="num">Rs. {money(row.cgst_amount)}</td>
                  <td className="num">Rs. {money(row.sgst_amount)}</td>
                  <td className="num">Rs. {money(row.igst_amount)}</td>
                  <td className="num">Rs. {money(row.round_off)}</td>
                  <td className="num">
                    <strong>Rs. {money(row.total_amount)}</strong>
                  </td>
                </tr>
              ))}
              <tr style={{ background: '#eef2f7', fontWeight: 700 }}>
                <td>{register.grand_total.month}</td>
                <td className="num">{register.grand_total.invoice_count}</td>
                <td className="num">Rs. {money(register.grand_total.taxable_value)}</td>
                <td className="num">Rs. {money(register.grand_total.cgst_amount)}</td>
                <td className="num">Rs. {money(register.grand_total.sgst_amount)}</td>
                <td className="num">Rs. {money(register.grand_total.igst_amount)}</td>
                <td className="num">Rs. {money(register.grand_total.round_off)}</td>
                <td className="num">Rs. {money(register.grand_total.total_amount)}</td>
              </tr>
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
