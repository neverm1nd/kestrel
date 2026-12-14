import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Panel, Btn } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

const xnum = (n) =>
  n === null || n === undefined ? '—' : Number(n).toLocaleString('en-IN', { maximumFractionDigits: 2 });

function Row({ k, children }) {
  return (
    <div>
      <span className="muted">{k}: </span>
      {children}
    </div>
  );
}

export default function JournalStats() {
  const [d, setD] = useState(null);
  const [error, setError] = useState('');

  async function load() {
    try {
      setD(await api('/api/pro/journal'));
      setError('');
    } catch (e) {
      setError('Failed: ' + e.message);
    }
  }

  useEffect(() => {
    load();
  }, []);

  const block = (title, obj) => (
    <>
      <div className="muted" style={{ marginTop: 6 }}>{title}</div>
      {Object.entries(obj || {}).map(([k, v]) => (
        <div key={k}>
          {k}: {v.trades} trades · net ₹{xnum(v.net)} · avg ₹{xnum(v.avg)}
        </div>
      ))}
    </>
  );

  return (
    <Panel title="Journal statistics" actions={<Btn small onClick={load}>Refresh</Btn>}>
      <div className="mono-body">
        {error && <div className="red-text">{error}</div>}
        {d && !d.trades && <div className="muted">{d.note}</div>}
        {d && d.trades ? (
          <>
            <Row k="Closed trades">{d.trades}</Row>
            <Row k="Net P&L">{'₹ ' + xnum(d.net)}</Row>
            <Row k="Win rate">{d.win_rate + '%'}</Row>
            <Row k="Avg win / avg loss">{`₹ ${xnum(d.avg_win)} / ₹ ${xnum(d.avg_loss)}`}</Row>
            <Row k="Expectancy per trade">{'₹ ' + xnum(d.expectancy)}</Row>
            {d.followed_plan_pct !== null && <Row k="Followed plan">{d.followed_plan_pct + '%'}</Row>}
            {block('By strategy', d.by_strategy)}
            {block('By weekday', d.by_weekday)}
          </>
        ) : null}
      </div>
    </Panel>
  );
}
