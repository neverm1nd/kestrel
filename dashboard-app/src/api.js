// API helper. Mirrors the old dashboard: every call carries X-Kestrel-Client,
// errors are reported to the error sink (the System Console), and server
// outages (502/503/504 or a network failure) are reported through the outage sink.
let errorSink = null;
let outageSink = null;

export function setErrorSink(fn) {
  errorSink = fn;
}
export function setOutageSink(fn) {
  outageSink = fn;
}

export async function api(path, opts = {}) {
  const headers = { 'X-Kestrel-Client': 'dashboard', ...(opts.headers || {}) };
  let body = opts.body;
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    if (typeof body !== 'string') body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch(path, { method: opts.method || 'GET', headers, body });
  } catch {
    const msg = 'Cannot reach the Kestrel server. Is it running?';
    outageSink?.(true);
    errorSink?.(msg, 'error', true);
    const err = new Error(msg);
    err.outage = true;
    throw err;
  }
  if (!r.ok) {
    let detail = '';
    try {
      detail = (await r.json()).detail || '';
    } catch {
      detail = '';
    }
    if (typeof detail !== 'string') detail = JSON.stringify(detail);
    const msg = detail || `Kestrel returned ${r.status} ${r.statusText || ''}`.trim();
    const outage = [502, 503, 504].includes(r.status);
    if (outage) outageSink?.(true);
    errorSink?.(msg, 'error', outage);
    const err = new Error(msg);
    err.outage = outage;
    throw err;
  }
  outageSink?.(false);
  return r.json();
}
