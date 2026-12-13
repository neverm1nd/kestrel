import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel, Btn, Badge, DataTable, Empty, Select, money, toneOf } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

const STRATEGIES = [
  ['', 'All Strategies'],
  ['short_strangle', 'Short Strangle'],
  ['iron_condor', 'Iron Condor'],
  ['credit_spread', 'Credit Spread'],
];
const STATUSES = [
  ['', 'All Status'],
  ['entered', 'Open'],
  ['exited', 'Closed'],
];

// Win rate and expectancy by Day Trend bias bucket and by each factor's vote.
const BUCKET_ORDER = ['below -0.25', '-0.25 to +0.25', 'above +0.25'];

function statCell(s) {
  if (!s || !s.n) return <span className="dim">--</span>;
  return (
    <span>
      {s.win_rate}% · {money(s.expectancy)} <span className="dim">· n={s.n}</span>
    </span>
  );
}

function Attribution() {
  const [data, setData] = useState(null);

  useEffect(() => {
    api('/api/journal/attribution')
      .then(setData)
      .catch(() => setData({ error: true }));
  }, []);

  if (!data) {
    return (
      <Panel title="Factor attribution">
        <div className="muted">Loading...</div>
      </Panel>
    );
  }
  if (data.error) {
    return (
      <Panel title="Factor attribution">
        <div className="muted">Could not load attribution.</div>
      </Panel>
    );
  }

  return (
    <Panel title="Factor attribution">
      <div className="muted tiny">
        Closed trades with a Day Trend snapshot: {data.trades}. Each cell is win rate · expectancy per trade · trades.
        A factor group holds the trades taken while that factor voted that way, whatever the trade's direction.
        Small samples mean little.
      </div>
      {data.trades === 0 ? (
        <Empty>No closed trades with a Day Trend snapshot yet. Snapshots are recorded from the next trade onward.</Empty>
      ) : (
        <>
          <table className="data-table">
            <thead>
              <tr>
                <th>Bias score bucket</th>
                <th>Win rate · expectancy · trades</th>
              </tr>
            </thead>
            <tbody>
              {BUCKET_ORDER.map((b) => (
                <tr key={b}>
                  <td className="strong">{b}</td>
                  <td>{statCell(data.buckets[b])}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <table className="data-table">
            <thead>
              <tr>
                <th>Factor</th>
                <th>Bullish vote</th>
                <th>Neutral vote</th>
                <th>Bearish vote</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.factors).map(([key, f]) => (
                <tr key={key}>
                  <td className="strong">{f.name}</td>
                  <td>{statCell(f.bullish)}</td>
                  <td>{statCell(f.neutral)}</td>
                  <td>{statCell(f.bearish)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </Panel>
  );
}

export default function Journal() {
  const [strategy, setStrategy] = useState('');
  const [status, setStatus] = useState('');
  const [trades, setTrades] = useState(null);

  const load = useCallback(async () => {
    let url = '/api/journal/trades?limit=50';
    if (strategy) url += '&strategy=' + strategy;
    if (status) url += '&status=' + status;
    try {
      setTrades(await api(url));
    } catch {
      // The console shows the error.
    }
  }, [strategy, status]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="stack">
      <Panel
        title="Trade Journal"
        actions={
          <>
            <Select value={strategy} onChange={setStrategy} options={STRATEGIES} className="input small-input" />
            <Select value={status} onChange={setStatus} options={STATUSES} className="input small-input" />
            <Btn small onClick={load}>Load</Btn>
          </>
        }
      >
        <div className="scroll-box">
          {!trades ? (
            <div className="muted">Loading...</div>
          ) : trades.length === 0 ? (
            <Empty>No trades found</Empty>
          ) : (
            <DataTable
              columns={[
                { key: 'trade_date', label: 'Date', render: (t) => fmtDate(t.trade_date) },
                { key: 'underlying', label: 'Underlying', render: (t) => t.underlying || '--' },
                { key: 'strategy', label: 'Strategy', render: (t) => (t.strategy || '').replace(/_/g, ' ') },
                { key: 'regime_at_entry', label: 'Regime', render: (t) => t.regime_at_entry || '--' },
                { key: 'direction', label: 'Direction', render: (t) => t.direction || '--' },
                { key: 'max_risk_inr', label: 'Risk', num: true, render: (t) => money(t.max_risk_inr) },
                {
                  key: 'pnl_gross',
                  label: 'P&L',
                  num: true,
                  tone: (t) => toneOf(t.pnl_gross),
                  render: (t) => (t.pnl_gross != null ? money(t.pnl_gross) : '--'),
                },
                {
                  key: 'status',
                  label: 'Status',
                  render: (t) => <Badge tone={t.status === 'exited' ? 'blue' : 'amber'}>{t.status || '--'}</Badge>,
                },
                { key: 'emotion_at_entry', label: 'Emotion', render: (t) => t.emotion_at_entry || '--' },
              ]}
              rows={trades}
              rowKey={(t, i) => (t.trade_id || '') + i}
            />
          )}
        </div>
      </Panel>

      <Attribution />

      <Panel title="Daily Summary">
        <Empty>No trading data for today</Empty>
      </Panel>
    </div>
  );
}
