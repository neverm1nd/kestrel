import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { plainEnglish } from '../narrative.js';
import { Panel } from './ui.jsx';

// "What this means today": the Day Trend read in plain English. Reads the saved Day Trend view and refreshes it
// every 30 seconds, so the card follows the data as it changes.
const REFRESH_MS = 30000;
const COLLAPSE_KEY = 'kestrel.marketView.collapsed';

function readCollapsed() {
  try { return localStorage.getItem(COLLAPSE_KEY) === '1'; } catch { return false; }
}

// hideHeadline: the Market Bias screen shows the same headline as the Command Center, so it hides it there.
// When collapsed, the one-line headline stays visible and the detail sections hide. The choice is remembered.
export default function MarketView({ canTrade = null, hideHeadline = false }) {
  const [view, setView] = useState(null);
  const [err, setErr] = useState(null);
  const [collapsed, setCollapsed] = useState(readCollapsed);

  function toggle() {
    setCollapsed((c) => {
      const next = !c;
      try { localStorage.setItem(COLLAPSE_KEY, next ? '1' : '0'); } catch { /* private mode: keep in memory only */ }
      return next;
    });
  }

  useEffect(() => {
    let alive = true;
    const load = () =>
      api('/api/day-trend')
        .then((d) => { if (alive && d?.view) { setView(d.view); setErr(null); } })
        .catch((e) => { if (alive) setErr(e.message); });
    load();
    const id = setInterval(load, REFRESH_MS);
    return () => { alive = false; clearInterval(id); };
  }, []);

  const title = 'What this means today';
  if (!view) {
    return (
      <Panel title={title}>
        <div className="muted">{err ? `Could not read the Day Trend view: ${err}` : 'Waiting for the Day Trend read...'}</div>
      </Panel>
    );
  }
  const n = plainEnglish(view, canTrade);
  // On the Market Bias screen there is no headline to keep, so collapsing would leave an empty panel: no toggle there.
  const canCollapse = !hideHeadline;
  const isCollapsed = canCollapse && collapsed;
  const toggleBtn = canCollapse ? (
    <button type="button" className="btn ghost" onClick={toggle} aria-expanded={!isCollapsed}>
      {isCollapsed ? 'Show detail' : 'Hide detail'}
    </button>
  ) : null;
  return (
    <Panel title={title} actions={toggleBtn}>
      {!hideHeadline && <div className={`mv-headline ${n.tone}`}>{n.headline}</div>}
      {!isCollapsed && n.sections.map((s) => (
        <div key={s.key} className="mv-section">
          <div className="mv-title">{s.title}</div>
          {s.lines.map((l, i) => <p key={i} className="mv-line">{l}</p>)}
        </div>
      ))}
    </Panel>
  );
}
