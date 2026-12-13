import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel, Empty } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

const FILTERS = [
  ['all', 'All'],
  ['high', 'High impact'],
  ['medium', 'Medium +'],
];
const IMPACT_TONE = { high: 'red', medium: 'amber', low: 'dim' };

function signClass(pct) {
  return pct > 0 ? 'up' : pct < 0 ? 'down' : 'neutral';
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

  // Group global indices by region, with a header row when the region changes.
  const grouped = [];
  if (Array.isArray(global)) {
    let last = null;
    for (const r of global) {
      if (r.region !== last) {
        grouped.push({ header: r.region });
        last = r.region;
      }
      grouped.push({ row: r });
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
                {grouped.map((g, i) =>
                  g.header ? (
                    <tr key={'h' + i}>
                      <td colSpan={4} className="region">{g.header}</td>
                    </tr>
                  ) : (
                    <tr key={g.row.name}>
                      <td>
                        {g.row.name} <span className="dim">{g.row.country}</span>
                      </td>
                      <td className="num">{Number(g.row.price).toLocaleString('en-IN')}</td>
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
                    {i.source} · {i.ts ? fmtDate(new Date(i.ts).toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' })) + ' ' + new Date(i.ts).toLocaleString('en-IN', {
                      timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit',
                    }) : ''}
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
