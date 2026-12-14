import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel, Empty } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';
import { grouped, localeFor } from '../numfmt.js';

const FILTERS = [
  ['all', 'All'],
  ['high', 'High impact'],
  ['medium', 'Medium +'],
];
const IMPACT_TONE = { high: 'red', medium: 'amber', low: 'dim' };

function signClass(pct) {
  return pct > 0 ? 'up' : pct < 0 ? 'down' : 'neutral';
}

// published_at is an IST ISO string from the server, or null when the feed's date could not be read.
function newsTime(iso) {
  if (!iso) return 'date unknown';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'date unknown';
  const day = fmtDate(d.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' }));
  const time = d.toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit' });
  return `${day} ${time}`;
}

export default function Markets() {
  const [asOf, setAsOf] = useState('');
  const [global, setGlobal] = useState(null); // rows | { error }
  const [upcoming, setUpcoming] = useState(null);
  const [news, setNews] = useState([]);
  const [filter, setFilter] = useState('all');

  const load = useCallback(async () => {
    const [g, n, u] = await Promise.allSettled([
      api('/api/market/global'),
      api('/api/market/news'),
      api('/api/market/upcoming'),
    ]);
    setAsOf(new Date().toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata' }) + ' IST');
    setGlobal(g.status === 'fulfilled' && g.value.length ? g.value : { error: g.reason?.message || 'no rows returned' });
    setUpcoming(u.status === 'fulfilled' && u.value.length ? u.value : null);
    setNews(n.status === 'fulfilled' ? n.value : []);
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, 60000);
    return () => clearInterval(id);
  }, [load]);

  const pass = (i) =>
    filter === 'all' ||
    (filter === 'high' && i.impact === 'high') ||
    (filter === 'medium' && (i.impact === 'high' || i.impact === 'medium'));
  const items = news.filter(pass);

  // Group global indices by region, one header per region, in the order each region first appears.
  // Rows of a region are kept together, so a region never gets a second header further down.
  const regionRows = [];
  if (Array.isArray(global)) {
    const byRegion = new Map();
    for (const r of global) {
      if (!byRegion.has(r.region)) byRegion.set(r.region, []);
      byRegion.get(r.region).push(r);
    }
    for (const [region, rows] of byRegion) {
      regionRows.push({ header: region });
      for (const r of rows) regionRows.push({ row: r });
    }
  }

  return (
    <div className="stack">
      <div className="toolbar">
        <span className="amber caps">Global Indices &amp; News</span>
        <span className="grow" />
        <span className="muted">{asOf}</span>
      </div>

      <div className="grid-2">
        <Panel title="Global indices">
          {global?.error ? (
            <div className="muted">Global data unavailable right now ({global.error}).</div>
          ) : !global ? (
            <div className="muted">Loading...</div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>Index</th>
                  <th className="num">Price</th>
                  <th className="num">Chg</th>
                  <th className="num">%</th>
                </tr>
              </thead>
              <tbody>
                {regionRows.map((g, i) =>
                  g.header ? (
                    <tr key={'h' + i}>
                      <td colSpan={4} className="region">{g.header}</td>
                    </tr>
                  ) : (
                    <tr key={g.row.name}>
                      <td>
                        {g.row.name} <span className="dim">{g.row.country}</span>
                      </td>
                      <td className="num">{grouped(Number(g.row.price), 2, localeFor(g.row.country))}</td>
                      <td className={`num ${signClass(g.row.change_pct)}`}>
                        {g.row.change > 0 ? '+' : ''}
                        {g.row.change}
                      </td>
                      <td className={`num ${signClass(g.row.change_pct)}`}>
                        {g.row.change_pct > 0 ? '+' : ''}
                        {g.row.change_pct}%
                      </td>
                    </tr>
                  )
                )}
              </tbody>
            </table>
          )}
        </Panel>

        <Panel title="Upcoming events (next 90 days)">
          {!upcoming ? (
            <div className="muted">No upcoming high-impact events found.</div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Ccy</th>
                  <th>Event</th>
                  <th className="num">Fcst / Prev</th>
                </tr>
              </thead>
              <tbody>
                {upcoming.map((e, i) => (
                  <tr key={i}>
                    <td className="nowrap">
                      {fmtDate(String(e.date).slice(0, 10))} {e.time || ''}
                    </td>
                    <td className="muted">{e.country}</td>
                    <td>
                      {e.title}
                      {e.note && <div className="dim tiny">{e.note}</div>}
                    </td>
                    <td className="num muted nowrap">
                      {e.forecast || '—'} / {e.previous || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
      </div>

      <Panel
        title="Market news"
        actions={FILTERS.map(([k, label]) => (
          <button
            key={k}
            type="button"
            className={`chip ${filter === k ? 'on' : ''}`}
            onClick={() => setFilter(k)}
          >
            {label}
          </button>
        ))}
      >
        {items.length > 0 && (
          <div className="muted tiny">
            Headlines: {items.filter((i) => i.sentiment === 'Bullish').length} bullish ·{' '}
            {items.filter((i) => i.sentiment === 'Bearish').length} bearish ·{' '}
            {items.filter((i) => i.sentiment === 'Neutral').length} neutral. Sentiment is a keyword read of each
            headline, not a forecast.
          </div>
        )}
        <div className="news-list">
          {items.length ? (
            items.map((i, idx) => (
              <div className="news-item" key={(i.link || '') + idx}>
                <span className={`impact ${IMPACT_TONE[i.impact] || 'dim'}`}>{i.impact}</span>
                <div className="grow-min">
                  <a href={i.link} target="_blank" rel="noopener noreferrer">{i.title}</a>
                  <div className="dim tiny">
                    {i.source} · {newsTime(i.published_at)}
                  </div>
                  {i.sentiment && (
                    <div className="tiny">
                      <span className={i.sentiment === 'Bullish' ? 'green-text' : i.sentiment === 'Bearish' ? 'red-text' : 'dim'}>
                        {i.sentiment}
                      </span>
                      <span className="dim"> · {i.sectors?.length ? i.sectors.join(', ') : 'no sector match'}</span>
                    </div>
                  )}
                </div>
              </div>
            ))
          ) : (
            <Empty>No news matches this filter right now.</Empty>
          )}
        </div>
      </Panel>
    </div>
  );
}
