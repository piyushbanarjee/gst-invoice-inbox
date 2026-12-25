const TOKEN_KEY = 'gst_inbox_token';

export function getStoredToken() {
  return localStorage.getItem(TOKEN_KEY);
}

export function setStoredToken(token) {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

async function parseError(res) {
  try {
    const data = await res.json();
    if (typeof data.detail === 'string') return data.detail;
    return JSON.stringify(data.detail || data);
  } catch {
    return `${res.status} ${res.statusText}`;
  }
}

export async function apiRequest(path, options = {}) {
  const token = getStoredToken();
  const headers = new Headers(options.headers || {});
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  if (options.body && !(options.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(path, { ...options, headers });
  if (res.status === 401) {
    setStoredToken(null);
    window.dispatchEvent(new Event('gst-auth-expired'));
  }
  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  return res;
}

export async function apiJson(path, options = {}) {
  const res = await apiRequest(path, options);
  if (res.status === 204) return null;
  return res.json();
}

export async function fetchBlob(path) {
  const res = await apiRequest(path);
  return res.blob();
}

export async function downloadFile(path, fallbackFilename) {
  const res = await apiRequest(path);
  const disposition = res.headers.get('Content-Disposition') || '';
  const match = disposition.match(/filename="?([^"]+)"?/i);
  const filename = match ? match[1] : fallbackFilename;

  let excludedInvoices = [];
  const rawExcluded = res.headers.get('X-Excluded-Invoices');
  if (rawExcluded) {
    try {
      excludedInvoices = JSON.parse(rawExcluded);
    } catch {
      excludedInvoices = [];
    }
  }
  const approvedCount = Number(res.headers.get('X-Approved-Count') ?? 0);
  const exportedCount = Number(res.headers.get('X-Exported-Count') ?? 0);
  const excludedCount = Number(res.headers.get('X-Excluded-Count') ?? 0);

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);

  return { filename, approvedCount, exportedCount, excludedCount, excludedInvoices };
}
