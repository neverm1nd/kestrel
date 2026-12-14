import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Panel, Btn, Badge, DataTable, Empty, Select, Metric, money, toneOf } from '../components/ui.jsx';
import { formatINR, pnlClass } from '../format.js';
import { fmtDate } from '../dates.js';
import JournalStats from './JournalStats.jsx';

const STRATEGIES = [
  ['', 'All Strategies'],
  ['short_strangle', 'Short Strangle'],
  ['iron_condor', 'Iron Condor'],
  ['credit_spread', 'Credit Spread'],
  ['debit_directional', 'Debit / Directional'],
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

// Today's figures from the same Kite read as Today and Trade (/api/live/funds), so the numbers match.
function DailySummary() {
  const [f, setF] = useState(null);

  const load = useCallback(async () => {
    try {
      setF(await api('/api/live/funds'));
    } catch {
      // Keep the last value.
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, [load]);

  if (!f) return <Panel title="Daily Summary"><Empty>Loading today's Kite data…</Empty></Panel>;
  if (f.authenticated === false) return <Panel title="Daily Summary"><Empty>Connect to Kite to see today's orders.</Empty></Panel>;
  const orders = f.orders || [];
  return (
    <Panel title="Daily Summary · Kite, today">
      <div className="metric-row">
        <Metric label="Intraday MTM" value={formatINR(f.intraday_mtm)} valueTone={pnlClass(f.intraday_mtm)} sub="all Kite positions" />
        <Metric label="Realised" value={formatINR(f.realised)} valueTone={pnlClass(f.realised)} sub="as Kite reports it" />
        <Metric label="Unrealised" value={formatINR(f.unrealised)} valueTone={pnlClass(f.unrealised)} />
        <Metric label="Orders" value={`${orders.length}`} sub={`${f.orders_complete} complete · ${f.orders_rejected} rejected`} />
      </div>
      {orders.length === 0 ? (
        <Empty>No orders placed today</Empty>
      ) : (
        <DataTable
          columns={[
            { key: 'time', label: 'Time' },
            { key: 'tradingsymbol', label: 'Symbol' },
            { key: 'transaction_type', label: 'Side', tone: (o) => (o.transaction_type === 'BUY' ? 'up' : 'down') },
            { key: 'quantity', label: 'Qty', num: true },
            { key: 'price', label: 'Price', num: true, render: (o) => o.price || '--' },
            { key: 'status', label: 'Status' },
          ]}
          rows={orders.slice(0, 50)}
          rowKey={(o, i) => (o.order_id || '') + i}
        />
      )}
    </Panel>
  );
}

export default function Journal() {
  const [strategy, setStrategy] = useState('');
  const [status, setStatus] = useState('');
  const [trades, setTrades] = useState(null);
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState(null);
  const { syncVersion } = useStore();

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
  }, [load, syncVersion]);

  // Closed Kite trades into the journal now: Kestrel trades that are flat, and today's manual trades.
  async function syncKite() {
    setSyncing(true);
    setSyncMsg(null);
    try {
      const r = await api('/api/journal/sync-kite', { method: 'POST' });
      setSyncMsg(r.error ? r.error : `${r.manual.length} manual trade(s) recorded, ${r.closed} Kestrel trade(s) closed.`);
      await load();
    } catch (e) {
      setSyncMsg(`Sync failed: ${e.message}`);
    } finally {
      setSyncing(false);
    }
  }

  return (
    <div className="stack">
      <Panel
        title="Trade Journal"
        actions={
          <>
            <Select value={strategy} onChange={setStrategy} options={STRATEGIES} className="input small-input" />
            <Select value={status} onChange={setStatus} options={STATUSES} className="input small-input" />
            <Btn small onClick={load}>Load</Btn>
            <Btn small onClick={syncKite} disabled={syncing}>{syncing ? 'Syncing…' : 'Sync Kite Trades'}</Btn>
          </>
        }
      >
        {syncMsg && <div className="muted" style={{ marginBottom: 8 }}>{syncMsg}</div>}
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
                { key: 'source', label: 'Source', render: (t) => (t.source === 'manual' ? <Badge tone="amber">Manual</Badge> : 'Kestrel') },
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

      <DailySummary />
      <JournalStats />
    </div>
  );
}
