// Read-only API helper. Mirrors the old dashboard's GET handling.
// Every call carries X-Kestrel-Client, which the server expects.
export async function api(path) {
  const r = await fetch(path, { headers: { 'X-Kestrel-Client': 'dashboard' } });
  if (!r.ok) {
    let detail = '';
    try {
      detail = (await r.json()).detail || '';
    } catch {
      detail = '';
    }
    if (typeof detail !== 'string') detail = JSON.stringify(detail);
    throw new Error(detail || `Kestrel returned ${r.status}`);
  }
  return r.json();
}
