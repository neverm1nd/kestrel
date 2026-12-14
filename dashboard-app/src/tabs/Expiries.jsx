import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Empty } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';
import { grouped } from '../numfmt.js';

const INDEX_PICKS = ['NIFTY', 'SENSEX', 'BANKNIFTY'];
const REFRESH_MS = 20000;

// The server drops expired dates and rebuilds its cache each IST day.
export default function Expiries() {
  const { kite } = useStore();
  const [data, setData] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!kite.authenticated) return undefined;
    let cancelled = false;
    async function load() {
      try {
        const d = await api('/api/expiries?months=3');
        if (!cancelled) {
          setData(d);
          setError('');
        }
      } catch (e) {
        if (!cancelled) setError(e.message);
      }
    }
    load();
    const id = setInterval(load, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [kite.authenticated]);

  if (!kite.authenticated) {
    return <Empty>Connect to Kite to load expiries.</Empty>;
  }

  return (
    <div className="stack">
      <div className="toolbar">
        <span className="amber caps">Expiry Calendar</span>
        {data && <span className="muted">as of {fmtDate(data.as_of)}</span>}
        <span className="grow" />
        <span className="dim">Next 3 months · resets at 00:00 IST</span>
      </div>

      {error && <Empty>Could not load expiries: {error}</Empty>}
      {!data && !error && <div className="muted">Loading...</div>}
      {data && !data.groups.length && <Empty>No expiries in the next 3 months.</Empty>}
      {data?.groups.map((g) => (
        <ExpiryCard key={g.expiry} g={g} />
      ))}
    </div>
  );
}

function ExpiryCard({ g }) {
  const soon = g.days_left <= 2;
  const left = g.days_left === 0 ? 'EXPIRES TODAY' : `${g.days_left} day${g.days_left === 1 ? '' : 's'} left`;
  return (
    <div className={`expiry-card ${soon ? 'soon' : ''}`}>
      <div className="expiry-head">
        <span className="expiry-date">{fmtDate(g.expiry)}</span>
        <span className="muted">{g.weekday}</span>
        <span className={soon ? 'red-text' : 'cyan'}>{left}</span>
        <span className="grow" />
        <span className="dim">{grouped(g.contracts, 0)} contracts</span>
      </div>
      <div className="chips">
        {g.index_contracts.length === 0 ? (
          <span className="dim">no index contracts</span>
        ) : (
          g.index_contracts.map((c) => (
            <span key={c.name} className={`chip-static ${INDEX_PICKS.includes(c.name) ? 'pick' : ''}`}>
              {c.name} <span className="muted">{c.futures}F · {c.options}O</span>
            </span>
          ))
        )}
      </div>
      {g.stocks.length > 0 && (
        <details className="stocks">
          <summary>{grouped(g.stock_count, 0)} stock F&amp;O contracts expire this day</summary>
          <div className="stock-list">{g.stocks.join(' · ')}</div>
        </details>
      )}
    </div>
  );
}
