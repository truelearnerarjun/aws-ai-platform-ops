// Ops API client. The only module that talks to the network.
// Contract: docs/CONTRACTS.md, "Ops API". Every POST carries the SHA-256 of the exact
// body string in x-amz-content-sha256 (CloudFront OAC to a Lambda Function URL needs it).

const params = new URLSearchParams(location.search);
export const MOCK = params.get('mock') === '1';

const KEY_STORE = 'aiops.opsKey';

export class ApiError extends Error {
  constructor(status, message, data) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

export const opsKey = {
  get() {
    try { return sessionStorage.getItem(KEY_STORE) || ''; } catch { return ''; }
  },
  set(value) {
    try { sessionStorage.setItem(KEY_STORE, value); } catch { /* storage blocked */ }
    notify();
  },
  clear() {
    try { sessionStorage.removeItem(KEY_STORE); } catch { /* storage blocked */ }
    notify();
  },
};

const keyListeners = new Set();
export function onKeyChange(fn) { keyListeners.add(fn); }
function notify() { keyListeners.forEach((fn) => fn(opsKey.get())); }

export async function sha256Hex(text) {
  if (!globalThis.crypto || !crypto.subtle) {
    throw new ApiError(0, 'This browser cannot sign requests. Open the console over HTTPS.');
  }
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

let mockServer = null;
function mock() {
  // Cache the promise so concurrent first requests share one mock server.
  if (!mockServer) mockServer = import('./mock.js').then((mod) => mod.createMockServer(params));
  return mockServer;
}

function finish(status, data) {
  if (status >= 200 && status < 300) return data ?? {};
  const message = data && typeof data.error === 'string' ? data.error : `Request failed with status ${status}.`;
  throw new ApiError(status, message, data);
}

async function request(method, path, payload, { timeout = 15000 } = {}) {
  const headers = { accept: 'application/json' };
  let body;
  if (method === 'POST') {
    body = JSON.stringify(payload ?? {});
    headers['content-type'] = 'application/json';
    headers['x-amz-content-sha256'] = await sha256Hex(body);
    const key = opsKey.get();
    if (key) headers['x-ops-key'] = key;
  }

  if (MOCK) {
    const server = await mock();
    let res;
    try {
      res = await server.handle({ method, path, headers, body });
    } catch {
      throw new ApiError(0, 'Could not reach the Ops API.');
    }
    return finish(res.status, res.data);
  }

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  let res;
  try {
    res = await fetch(path, {
      method, headers, body, signal: ctrl.signal, cache: 'no-store', credentials: 'same-origin',
    });
  } catch (err) {
    throw new ApiError(0, err && err.name === 'AbortError'
      ? 'The Ops API took too long to answer.'
      : 'Could not reach the Ops API.');
  } finally {
    clearTimeout(timer);
  }
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON error page */ }
  return finish(res.status, data);
}

export const api = {
  health: () => request('GET', '/api/health'),
  status: () => request('GET', '/api/status'),
  events: (limit = 100) => request('GET', `/api/events?limit=${encodeURIComponent(limit)}`),
  chat: (messages) => request('POST', '/api/chat', { messages }, { timeout: 60000 }),
  chaos: (mode, seconds) => request('POST', '/api/chaos', { mode, duration_seconds: seconds }, { timeout: 20000 }),
  demo: (action, hours) => request('POST', '/api/demo', action === 'up' ? { action, hours } : { action }),
  authCheck: () => request('POST', '/api/auth/check', {}),
};
