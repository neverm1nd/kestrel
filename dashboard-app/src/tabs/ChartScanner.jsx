import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { biasOf } from './DayTrend.jsx';
import { Panel, Btn, Badge, Empty } from '../components/ui.jsx';

// Live 5m / 15m chart readings for the indexes and the strongest OI buildups, from /api/market/chart-scanner
// (scanner/chart_indicators.py). A row's Create Proposal button calls /api/engine/propose, which runs the full
// checklist and the chart gate (scanner/chart_gate.py). Nothing is placed: the proposal waits for approval.

const REFRESH_MS = 60_000;

const SETUP_LABEL = {
  STRONG_TREND_DEBIT: 'Debit, trend',
  TREND_DIRECTIONAL_CREDIT: 'Directional credit',
  RANGE_IRON_CONDOR: 'Iron condor, range',
  NO_TRADE: 'No trade',
};
const SETUP_TONE = {
  STRONG_TREND_DEBIT: 'green',
  TREND_DIRECTIONAL_CREDIT: 'blue',
  RANGE_IRON_CONDOR: 'amber',
  NO_TRADE: 'grey',
};

const num = (x, d = 2) => (x === null || x === undefined || Number.isNaN(Number(x)) ? '—' : Number(x).toFixed(d));
const trendTone = (t) => (t === 'BULLISH' ? 'up' : t === 'BEARISH' ? 'down' : 'neutral');

export default function ChartScanner() {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);
  const [bias, setBias] = useState(null);
  const [busy, setBusy] = useState({});
  const [msg, setMsg] = useState({});

  const load = useCallback(async () => {
    try {
      const data = await api('/api/market/chart-scanner');
      if (data.error) {
        setError(data.error);
        setRows([]);
      } else {
        setError(null);
        setRows(data.results || []);
      }
    } catch (e) {
      setError(`Could not load chart readings: ${e.message}`);
    }
  }, []);

  useEffect(() => {
    load();
    api('/api/day-trend').then((dt) => setBias(dt?.view ? biasOf(dt.view.factors || []).score : null)).catch(() => {});
    const t = setInterval(load, REFRESH_MS);
    return () => clearInterval(t);
  }, [load]);

  async function propose(row) {
    const f = row.facts || {};
    const sym = row.symbol;
    setBusy((b) => ({ ...b, [sym]: true }));
    setMsg((m) => ({ ...m, [sym]: null }));
    try {
      const biasQ = bias != null ? `&bias=${bias}` : '';
      const res = await api(`/api/engine/propose?underlying=${sym}&expiry=${f.expiry}${biasQ}`, { method: 'POST' });
      const text = res?.verdict === 'SUGGEST'
        ? `Proposal ${res.proposal?.proposal_id || ''} created. Approve it in the Trade tab.`
        : (res?.reason || res?.verdict || 'No proposal.');
      setMsg((m) => ({ ...m, [sym]: text }));
    } catch (e) {
      setMsg((m) => ({ ...m, [sym]: `Proposal failed: ${e.message}` }));
    } finally {
      setBusy((b) => ({ ...b, [sym]: false }));
    }
  }

  return (
    <div className="chart-scanner">
      <Panel
        title="Chart Scanner"
        badge={rows ? <Badge tone="blue">{rows.length} symbols</Badge> : null}
        actions={<Btn small onClick={load}>Refresh</Btn>}
      >
        <p className="muted">
          Indexes plus the strongest OI buildups. Refreshes every minute. Bias from Day Trend:{' '}
          {bias != null ? bias.toFixed(2) : 'not saved yet'}.
        </p>
        {error && <Empty>{error}</Empty>}
        {rows && rows.length === 0 && !error && <Empty>No readings yet.</Empty>}
        {rows && rows.length > 0 && (
          <div className="table-wrap" style={{ overflowX: 'auto' }}>
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Recommended</th>
                  <th>Price</th>
                  <th>VWAP</th>
                  <th>1-SD band</th>
                  <th>ST 15m</th>
                  <th>ST 5m</th>
                  <th>ADX</th>
                  <th>RSI 5m</th>
                  <th>ORB</th>
                  <th>IV-RV</th>
                  <th>DTE</th>
                  <th>Stop</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const f = r.facts || {};
                  const canPropose = r.setup !== 'NO_TRADE' && f.expiry && !busy[r.symbol];
                  return (
                    <tr key={r.symbol}>
                      <td><strong>{r.symbol}</strong></td>
                      <td>
                        <Badge tone={SETUP_TONE[r.setup] || 'grey'}>{SETUP_LABEL[r.setup] || r.setup}</Badge>
                        {r.direction && <span className="muted"> {r.direction}</span>}
                        {r.setup === 'NO_TRADE' && r.reasons?.length > 0 && (
                          <div className="muted small">{r.reasons.slice(0, 2).join(' · ')}</div>
                        )}
                      </td>
                      <td>{num(f.ltp)}</td>
                      <td>{num(f.vwap)}</td>
                      <td>{num(f.vwap_lower_1)} – {num(f.vwap_upper_1)}</td>
                      <td className={trendTone(f.st15_trend)}>{f.st15_trend || '—'} {num(f.st15_line)}</td>
                      <td className={trendTone(f.st5_trend)}>{f.st5_trend || '—'}{f.aligned ? ' ✓' : ' ✗'}</td>
                      <td>{num(f.adx, 1)}</td>
                      <td>{num(f.rsi14_5m, 1)}</td>
                      <td>{f.orb_status || '—'}</td>
                      <td className={f.iv_rv > 0 ? 'down' : f.iv_rv < 0 ? 'up' : ''}>{num(f.iv_rv, 1)}</td>
                      <td>{f.dte ?? '—'}</td>
                      <td>{r.stop_level != null ? `${r.stop_basis} ${num(r.stop_level)}` : '—'}</td>
                      <td>
                        <Btn small disabled={!canPropose} onClick={() => propose(r)}>
                          {busy[r.symbol] ? 'Proposing…' : 'Create Proposal'}
                        </Btn>
                        {msg[r.symbol] && <div className="muted small">{msg[r.symbol]}</div>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}
