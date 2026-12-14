import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Panel, Btn, Badge, DataTable, Empty, Metric, money, toneOf } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';
import { nseOpen, runningLabel } from '../marketHours.js';
import { fixed } from '../numfmt.js';

const RISK_MS = 600000;
const ACCOUNT_MS = 30000;
const MONITOR_MS = 15000;
const POSITIONS_MS = 5000;

export default function Positions() {
  const { kite, log } = useStore();
  const authed = kite.authenticated;
  const [liveRisk, setLiveRisk] = useState(null); // { error } | { data }
  const [riskBox, setRiskBox] = useState(null);
  const [limit, setLimit] = useState('');
  const [limitMsg, setLimitMsg] = useState({ text: '', tone: '' });
  const [account, setAccount] = useState(null);
  const [monitor, setMonitor] = useState(null);
  const [kitePos, setKitePos] = useState([]);
  const [orders, setOrders] = useState(null);
  const limitSet = useRef(false);

  const loadLiveRisk = useCallback(async () => {
    if (!authed) return;
    try {
      setLiveRisk({ data: await api('/api/live/risk') });
    } catch (e) {
      setLiveRisk({ error: e.message });
    }
  }, [authed]);

  const loadRiskBox = useCallback(async () => {
    if (!authed) return;
    try {
      const r = await api('/api/risk');
      if (!limitSet.current) {
        setLimit(String(r.daily_loss_limit ?? ''));
        limitSet.current = true;
      }
      setRiskBox(r);
    } catch {
      // Keep the last value.
    }
  }, [authed]);

  const loadAccount = useCallback(async () => {
    if (!authed) {
      setAccount({ note: 'Connect to Kite to see your account value and P&L.' });
      return;
    }
    try {
      setAccount(await api('/api/account'));
    } catch (e) {
      setAccount({ note: 'Account unavailable: ' + e.message });
    }
  }, [authed]);

  const loadMonitor = useCallback(async () => {
    try {
      setMonitor(await api('/api/monitor/positions'));
    } catch {
      // Keep the last value.
    }
  }, []);

  const loadKitePositions = useCallback(async () => {
    if (!authed) return;
    try {
      const d = await api('/api/live/positions');
      // Kite lists open positions under both 'day' and 'net'. Use 'net' only.
      setKitePos((d.net || []).filter((p) => p.quantity !== 0));
    } catch {
      // Keep the last value.
    }
  }, [authed]);

  const loadOrders = useCallback(async () => {
    if (!authed) return;
    try {
      setOrders(await api('/api/live/orders'));
    } catch {
      // Keep the last value.
    }
  }, [authed]);

  useEffect(() => {
    loadLiveRisk();
    loadRiskBox();
    loadAccount();
    loadMonitor();
    loadKitePositions();
    loadOrders();
    const timers = [
      setInterval(loadLiveRisk, RISK_MS),
      setInterval(loadRiskBox, RISK_MS),
      setInterval(loadAccount, ACCOUNT_MS),
      setInterval(loadMonitor, MONITOR_MS),
      setInterval(loadKitePositions, POSITIONS_MS),
    ];
    return () => timers.forEach(clearInterval);
  }, [loadLiveRisk, loadRiskBox, loadAccount, loadMonitor, loadKitePositions, loadOrders]);

  async function setRiskLimit() {
    try {
      const d = await api('/api/risk/limit', { method: 'POST', body: { max_daily_loss_inr: Number(limit) } });
      setLimitMsg({
        text: d.lock_active ? "Saved. Still locked: today's loss is beyond this limit." : 'Saved.',
        tone: 'green',
      });
    } catch (e) {
      setLimitMsg({ text: e.message, tone: 'red' });
    }
    loadRiskBox();
  }

  async function startMonitor() {
    try {
      await api('/api/monitor/start', { method: 'POST' });
      log('Position monitor started', 'success');
      loadMonitor();
    } catch {
      // The console already shows the error.
    }
  }

  async function stopMonitor() {
    try {
      await api('/api/monitor/stop', { method: 'POST' });
      log('Position monitor stopped', 'warn');
      loadMonitor();
    } catch {
      // The console already shows the error.
    }
  }

  const monitorRunning = !!monitor?.running;

  return (
    <div className="stack">
      <Panel title="Live risk, refreshed every 10 min"
        actions={<Btn small onClick={loadLiveRisk}>Refresh</Btn>}>
        {!authed ? (
          <div className="muted">Connect to Kite to see risk.</div>
        ) : liveRisk?.error ? (
          <div className="red-text">Risk unavailable: {liveRisk.error}</div>
        ) : liveRisk?.data ? (
          <LiveRisk d={liveRisk.data} />
        ) : (
          <div className="muted">Loading...</div>
        )}
      </Panel>

      <Panel title="Daily loss limit · realised + unrealised">
        {!authed ? (
          <div className="muted">Connect to Kite to set the loss limit.</div>
        ) : (
          <>
            <div className="inline-row">
              <span>{'₹'}</span>
              <input type="number" min="1000" step="1000" className="input" value={limit}
                onChange={(e) => setLimit(e.target.value)} />
              <Btn onClick={setRiskLimit}>Set limit</Btn>
              <span style={{ color: limitMsg.tone === 'red' ? 'var(--red)' : 'var(--green)' }}>{limitMsg.text}</span>
            </div>
            {riskBox && <RiskStatus r={riskBox} />}
          </>
        )}
      </Panel>

      <Panel title="Account">
        {!account ? (
          <div className="muted">Loading...</div>
        ) : account.note ? (
          <div className="muted">{account.note}</div>
        ) : (
          <AccountView a={account} />
        )}
      </Panel>

      <div className="grid-2">
        <Panel title="Position Monitor"
          badge={<Badge tone={monitorRunning && nseOpen() ? 'green' : monitorRunning ? 'amber' : 'red'}>{runningLabel(monitorRunning, nseOpen())}</Badge>}
          actions={<>
            <Btn tone="green" small onClick={startMonitor}>Start</Btn>
            <Btn tone="red" small onClick={stopMonitor}>Stop</Btn>
          </>}>
          {monitor?.positions?.length ? (
            <DataTable
              columns={[
                { key: 'tradingsymbol', label: 'Symbol' },
                { key: 'strategy', label: 'Strategy', render: (p) => (p.strategy || '').replace(/_/g, ' ') },
                { key: 'quantity', label: 'Qty', num: true },
                { key: 'entry_price', label: 'Entry', num: true },
                { key: 'stop_loss', label: 'SL', num: true, tone: () => 'down' },
                { key: 'target', label: 'Target', num: true, tone: () => 'up' },
              ]}
              rows={monitor.positions}
              rowKey={(p, i) => p.tradingsymbol + i}
            />
          ) : (
            <Empty>No positions being monitored</Empty>
          )}
        </Panel>

        <Panel title="Kite Positions" actions={<Btn small onClick={loadKitePositions}>Refresh</Btn>}>
          {!authed ? (
            <Empty>Connect Kite to see live positions</Empty>
          ) : kitePos.length === 0 ? (
            <Empty>No open positions</Empty>
          ) : (
            <DataTable
              columns={[
                { key: 'tradingsymbol', label: 'Symbol' },
                { key: 'quantity', label: 'Qty', num: true },
                { key: 'average_price', label: 'Avg Price', num: true },
                { key: 'last_price', label: 'LTP', num: true, render: (p) => (p.last_price ? fixed(p.last_price, 2) : '--') },
                { key: 'pnl', label: 'P&L', num: true, tone: (p) => toneOf(p.pnl), render: (p) => money(p.pnl) },
              ]}
              rows={kitePos}
              rowKey={(p) => p.tradingsymbol}
            />
          )}
        </Panel>
      </div>

      <Panel title="Today's Orders" actions={<Btn small onClick={loadOrders}>Refresh</Btn>}>
        {!authed ? (
          <Empty>Connect Kite to see orders</Empty>
        ) : !orders ? (
          <div className="muted">Loading...</div>
        ) : orders.length === 0 ? (
          <Empty>No orders today</Empty>
        ) : (
          <DataTable
            columns={[
              { key: 'time', label: 'Time', render: (o) => (o.order_timestamp || '').substring(11, 19) },
              { key: 'tradingsymbol', label: 'Symbol' },
              { key: 'transaction_type', label: 'Type', tone: (o) => (o.transaction_type === 'BUY' ? 'up' : 'down') },
              { key: 'quantity', label: 'Qty', num: true },
              { key: 'price', label: 'Price', num: true, render: (o) => (o.price || o.average_price ? fixed(o.price || o.average_price, 2) : '--') },
              {
                key: 'status',
                label: 'Status',
                render: (o) => (
                  <Badge tone={o.status === 'COMPLETE' ? 'green' : o.status === 'REJECTED' ? 'red' : 'amber'}>
                    {o.status}
                  </Badge>
                ),
              },
            ]}
            rows={orders.slice(0, 20)}
            rowKey={(o, i) => (o.order_id || '') + i}
          />
        )}
      </Panel>
    </div>
  );
}

function LiveRisk({ d }) {
  const s = d.summary;
  return (
    <>
      <div className="muted" style={{ marginBottom: 8 }}>
        P&amp;L <b className={toneOf(s.total_pnl)}>{money(s.total_pnl)}</b> · limit {money(-Math.abs(s.limit))} · used{' '}
        {s.limit_used_pct}% · net delta {s.net_delta_units}
        {s.breached && <b className="red-text"> · LIMIT BREACHED</b>}
        <span> · updated {(d.updated_at || '').substring(11, 19)}</span>
      </div>
      {d.rows?.length ? (
        <DataTable
          columns={[
            { key: 'tradingsymbol', label: 'Symbol' },
            { key: 'side', label: 'Side' },
            { key: 'quantity', label: 'Qty', num: true },
            { key: 'pnl', label: 'P&L', num: true, tone: (r) => toneOf(r.pnl), render: (r) => money(r.pnl) },
            { key: 'distance_pct', label: 'Spot away', num: true, render: (r) => (r.distance_pct ?? '--') + '%' },
            { key: 'itm_chance_pct', label: 'ITM chance', num: true, render: (r) => (r.itm_chance_pct ?? '--') + '%' },
            { key: 'delta', label: 'Delta', num: true },
            { key: 'iv', label: 'IV', num: true },
          ]}
          rows={d.rows}
          rowKey={(r, i) => r.tradingsymbol + i}
        />
      ) : (
        <div className="muted">No open option positions.</div>
      )}
    </>
  );
}

function RiskStatus({ r }) {
  const daily = r.checks?.find((c) => c.rule === 'Daily loss limit');
  const lockOn = !!r.lock_active;
  return (
    <div className="risk-status">
      <span className="muted">Today: </span>
      <span className={lockOn ? 'red-text' : ''}>{daily ? daily.value : '—'}</span>
      <span className="muted"> · limit </span>
      {daily ? daily.limit : '—'}
      <span className={`status-tail ${lockOn ? 'red-text' : 'green-text'}`}>
        {lockOn ? 'LOCKED for today: new entries blocked, exits allowed' : 'open'}
      </span>
    </div>
  );
}

function AccountView({ a }) {
  const tile = (label, value, tone = '', sub) => (
    <div className="tile">
      <div className="tile-label">{label}</div>
      <div className={`tile-value ${tone}`}>{value}</div>
      {sub && <div className="tile-sub">{sub}</div>}
    </div>
  );
  const rupees = (n) => '₹ ' + Number(n).toLocaleString('en-IN', { maximumFractionDigits: 0 });
  const periods = ['week', 'month', 'ytd'];
  return (
    <>
      <div className="muted" style={{ marginBottom: 8 }}>Account · as of {fmtDate(a.as_of)}</div>
      <div className="tile-grid">
        {tile('Account value', rupees(a.account_value))}
        {tile('Cash available', rupees(a.cash_available))}
        {tile('Holdings value', rupees(a.holdings_value))}
        {tile('Today (Kite)', money(a.today_pnl), toneOf(a.today_pnl))}
        {tile('Unrealised', money(a.unrealised_pnl), toneOf(a.unrealised_pnl))}
      </div>
      <div className="muted" style={{ margin: '12px 0 8px' }}>Realised P&amp;L · recorded by Kestrel</div>
      <div className="tile-grid">
        {periods.map((k) => {
          const p = a.pnl[k];
          const label = k === 'ytd' ? 'YTD' : k.charAt(0).toUpperCase() + k.slice(1);
          return tile(label, money(p.pnl), toneOf(p.pnl), `${p.trades} trades · since ${fmtDate(p.since)}`);
        })}
      </div>
      <div className="fine-print">
        Kite's API doesn't return past realised P&amp;L, so week, month and YTD cover only trades placed through
        Kestrel{a.journal_first_trade ? ` (first on ${a.journal_first_trade})` : ' (none recorded yet)'}. Earlier
        trades need a Console P&amp;L export.
      </div>
    </>
  );
}
