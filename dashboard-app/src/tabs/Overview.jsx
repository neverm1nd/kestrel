import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { formatINR, pnlClass } from '../format.js';
import { biasOf, regimeTag } from './DayTrend.jsx';
import MarketView from '../components/MarketView.jsx';
import { ivRv, spotVsMaxPain, pctText } from '../levels.js';
import { grouped, signed } from '../numfmt.js';

// Live cockpit. Reads the Day Trend view (the same numbers the Day Trend screen shows), Kite, and the
// order manager. Nothing here places an order by itself; Approve and Reject call the Trade tab's endpoints.
const REFRESH_MS = 30000;
// Engine scan checkpoints, IST (keep in step with scanner/telegram_ops.py ENGINE_SLOTS).
const SCAN_SLOTS = [
  [9, 25], [10, 30], [12, 0], [13, 30], [14, 30],
];

// IST weekday and seconds since midnight, from the browser clock.
function istNow(now) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata', hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit', weekday: 'short',
  }).formatToParts(now);
  const get = (t) => parts.find((p) => p.type === t)?.value;
  return {
    weekday: !['Sat', 'Sun'].includes(get('weekday')),
    secs: Number(get('hour')) * 3600 + Number(get('minute')) * 60 + Number(get('second')),
  };
}

function nextScan(now) {
  const { weekday, secs } = istNow(now);
  if (!weekday) return { label: 'Next trading day', secsLeft: null };
  for (const [h, m] of SCAN_SLOTS) {
    if (secs < h * 3600 + m * 60) {
      return { label: `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`, secsLeft: h * 3600 + m * 60 - secs };
    }
  }
  return { label: 'Tomorrow 09:25', secsLeft: null };
}

// New entries (Approve) run 09:25 to 15:15 IST on trading days. Same rule as the server's approve path.
function entryWindow(now) {
  const { weekday, secs } = istNow(now);
  if (!weekday) return { open: false, badge: 'Closed: weekend' };
  if (secs < 9 * 3600 + 25 * 60) return { open: false, badge: 'Entries open 09:25 IST' };
  if (secs > 15 * 3600 + 15 * 60) return { open: false, badge: 'Entries closed after 15:15 IST' };
  return { open: true, badge: 'Entries open until 15:15 IST' };
}

function fmtCountdown(sec) {
  if (sec === null || sec === undefined) return '--';
  if (sec <= 0) return 'expired';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

const pct = pctText;
const num = (n, d = 2) => (isNum(n) ? n.toFixed(d) : '--');
const isNum = (n) => typeof n === 'number' && Number.isFinite(n);

// Futures price against its session VWAP. Shows why there is no reading when there is none.
function vwapLine(v) {
  if (!v) return 'VWAP --';
  if (v.error) return `VWAP ${v.error}`;
  return `VWAP ${Number(v.vwap).toLocaleString('en-IN', { maximumFractionDigits: 2 })} · ${v.side} (${signed(v.pct, 2, '%')})`;
}

export default function Overview({ onNavigate }) {
  const [now, setNow] = useState(() => new Date());
  // Command Center collapse: hides everything below the headline panel. Remembered on the device.
  const [cmdCollapsed, setCmdCollapsed] = useState(() => {
    try { return localStorage.getItem('kestrel.commandCenter.collapsed') === '1'; } catch { return false; }
  });
  function toggleCmd() {
    setCmdCollapsed((c) => {
      const next = !c;
      try { localStorage.setItem('kestrel.commandCenter.collapsed', next ? '1' : '0'); } catch { /* keep in memory */ }
      return next;
    });
  }
  const [snap, setSnap] = useState(null);
  const [view, setView] = useState(null); // Day Trend view, cached and live
  const [risk, setRisk] = useState(null);
  const [ve, setVe] = useState(null); // live volatility edge: same feed as Day Trend
  const [opt, setOpt] = useState(null); // latest stored NIFTY chain reading: same source as Day Trend and Proposals
  const [funds, setFunds] = useState(null); // /api/live/funds: the one source for margin and MTM
  const [vwapN, setVwapN] = useState(null); // NIFTY futures VWAP from 1-minute bars
  const [vwapB, setVwapB] = useState(null); // BANKNIFTY futures VWAP
  const [liveRisk, setLiveRisk] = useState(null);
  const [expiry, setExpiry] = useState(null);
  const [pending, setPending] = useState([]);
  const [pendingAt, setPendingAt] = useState(0);
  const [canTradeOpen, setCanTradeOpen] = useState(false);
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState('');

  const loadAll = useCallback(async () => {
    const grab = async (path, apply) => {
      try {
        apply(await api(path));
      } catch {
        // Keep the last good value; each panel shows its own empty state.
      }
    };
    await Promise.all([
      grab('/api/day-trend', (r) => {
        if (r?.view) setView(r.view);
      }),
      grab('/api/live/snapshot', setSnap),
      grab('/api/risk', setRisk),
      grab('/api/live/funds', setFunds),
      grab('/api/market/vwap?underlying=NIFTY', setVwapN),
      grab('/api/market/vwap?underlying=BANKNIFTY', setVwapB),
      grab('/api/volatility/edge', setVe),
      grab('/api/market/option-context', setOpt),
      grab('/api/live/risk', setLiveRisk),
      grab('/api/expiry/status', setExpiry),
      grab('/api/trade/proposals?status=pending', (rows) => {
        setPending(Array.isArray(rows) ? rows : []);
        setPendingAt(Date.now());
      }),
    ]);
  }, []);

  useEffect(() => {
    loadAll();
    const id = setInterval(loadAll, REFRESH_MS);
    return () => clearInterval(id);
  }, [loadAll]);

  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);

  // ---- Derived values ----
  const factors = view?.factors || [];
  const bias = biasOf(factors);
  const vol = view?.vol || null;
  // IV and RV from the live feed when it answers, else the saved view. The spread is computed from them.
  const ivr = ivRv(isNum(ve?.iv) ? ve.iv : vol?.iv, isNum(ve?.rv30) ? ve.rv30 : vol?.rv30);
  const spread = ivr.spread;
  const tag = regimeTag(bias.score, spread);
  const straddle = vol?.straddle || null;
  // One VIX for the whole screen: live if available, otherwise the Day Trend VIX.
  const vixLive = isNum(snap?.india_vix) && snap.india_vix > 0 ? snap.india_vix : null;
  const vix = vixLive ?? (isNum(view?.context?.vix) ? view.context.vix : null);
  const nifty = isNum(snap?.nifty_spot) && snap.nifty_spot > 0 ? snap.nifty_spot : null;
  const bnf = isNum(snap?.banknifty_spot) && snap.banknifty_spot > 0 ? snap.banknifty_spot : null;
  // Persisted in the saved Day Trend view: the 09:20 straddle capture stores max pain inside vol.straddle.
  // Max pain and its spot come from one chain reading. Falls back to the 09:20 straddle when none is stored.
  const liveChain = opt?.live || null;
  const maxPain = isNum(liveChain?.max_pain) ? liveChain.max_pain : isNum(straddle?.max_pain) ? straddle.max_pain : null;
  const mpDist = spotVsMaxPain(nifty, maxPain);
  const niftyExp = expiry?.expiries?.find((e) => e.underlying === 'NIFTY');
  const scan = nextScan(now);
  const entry = entryWindow(now);

  const s = risk?.state || {};
  const dd = s.drawdown_pct || 0;
  const ddColor = dd < 5 ? 'var(--green)' : dd < 10 ? 'var(--amber)' : 'var(--red)';
  const fundsOk = funds?.authenticated !== false && isNum(funds?.available);
  const avail = fundsOk ? funds.available : null;
  const used = fundsOk ? funds.used_margin : null; // clamped at 0 in core/kite_funds.py
  const mtm = fundsOk && isNum(funds.intraday_mtm) ? funds.intraday_mtm : null;
  const usedPct = fundsOk && isNum(funds.used_pct) ? funds.used_pct : null;
  const blockedChecks = (risk?.checks || []).filter((c) => c.passed === false || c.ok === false);

  // ---- Actions ----
  async function generateProposal() {
    setBusy('gen');
    setMsg('');
    try {
      const nearest = await api('/api/engine/nearest-expiry?underlying=NIFTY');
      const biasQ = bias.score === null ? '' : `&bias=${bias.score}`;
      const res = await api(`/api/engine/propose?underlying=NIFTY&expiry=${nearest.expiry}${biasQ}`, { method: 'POST' });
      if (res?.proposal) {
        setMsg(`Proposal ${res.proposal.proposal_id} created.`);
        onNavigate?.('trade');
      } else {
        setMsg(res?.reason || 'No proposal: the checklist did not pass.');
      }
    } catch (e) {
      setMsg('Could not generate a proposal: ' + e.message);
    } finally {
      setBusy('');
      loadAll();
    }
  }

  async function decide(id, action) {
    setBusy(id);
    setMsg('');
    try {
      const out = await api(`/api/trade/${action}/${id}`, { method: 'POST' });
      setMsg(out?.message || (action === 'approve' ? `Placed ${id}.` : `Rejected ${id}.`));
    } catch (e) {
      setMsg(e.message);
    } finally {
      setBusy('');
      loadAll();
    }
  }

  const positions = liveRisk?.rows || [];
  const optionRows = positions.filter((r) => r.kind === 'option');
  const otherRows = positions.filter((r) => r.kind !== 'option');
  // Seconds left on a pending proposal, counted down from the last load.
  const pendingLeft = (p) => (isNum(p.ttl_remaining_sec) ? p.ttl_remaining_sec - (now.getTime() - pendingAt) / 1000 : null);

  return (
    <div className={`overview${cmdCollapsed ? ' cmd-collapsed' : ''}`}>
      <div className="cmd-toggle-row">
        <button type="button" className="btn" onClick={toggleCmd} aria-expanded={!cmdCollapsed}>
          {cmdCollapsed ? 'Show Command Center' : 'Hide Command Center'}
        </button>
      </div>
      <MarketView canTrade={risk?.can_trade ?? null} />
      {/* 1. Top strip: four cards */}
      <div className="metric-grid">
        <section className="metric">
          <div className="metric-label">NIFTY 50</div>
          <div className="metric-value">{nifty ? nifty.toLocaleString('en-IN') : '--'}</div>
          <div className={`metric-sub ${pnlClass(snap?.nifty_change_pct)}`}>{pct(snap?.nifty_change_pct)}</div>
          <div className="muted tiny">Max pain {maxPain ? maxPain.toLocaleString('en-IN') : '--'} ({pct(mpDist)}) · {vwapLine(vwapN)}</div>
        </section>
        <section className="metric">
          <div className="metric-label">BANK NIFTY</div>
          <div className="metric-value">{bnf ? bnf.toLocaleString('en-IN') : '--'}</div>
          <div className={`metric-sub ${pnlClass(snap?.banknifty_change_pct)}`}>{pct(snap?.banknifty_change_pct)}</div>
          <div className="muted tiny">{vwapLine(vwapB)}</div>
        </section>
        <section className="metric">
          <div className="metric-label">Volatility &amp; range</div>
          <div className="metric-value">VIX {num(vix)}</div>
          <div className="metric-sub">
            IV−RV {num(spread)} · IVP {isNum(vol?.ivp) ? vol.ivp.toFixed(0) + '%' : '--'}
          </div>
          <div className="muted tiny">
            1-SD range {straddle && nifty !== null ? `${grouped(straddle.lower, 0)} to ${grouped(straddle.upper, 0)}` : '--'}
          </div>
        </section>
        <section className="metric">
          <div className="metric-label">Next scan &amp; expiry</div>
          <div className="metric-value">{scan.label}</div>
          <div className="metric-sub">{scan.secsLeft === null ? 'no scan today' : `in ${fmtCountdown(scan.secsLeft)}`}</div>
          <div className="muted tiny">
            NIFTY DTE {niftyExp?.dte ?? '--'}{niftyExp?.expiry ? ` · ${niftyExp.expiry}` : ''}
          </div>
        </section>
      </div>

      {/* 2. Live playbook, synced from Day Trend */}
      <section className="panel">
        <header className="panel-header">
          <span className="panel-title">Live playbook</span>
          <span className={`badge ${tag?.tone === 'up' ? 'green' : tag?.tone === 'down' ? 'red' : 'blue'}`}>
            {tag ? tag.label : 'NO TAG'}
          </span>
        </header>
        <div className="panel-body">
          {!view ? (
            <div className="empty">No Day Trend view yet. Open the Day Trend tab once today.</div>
          ) : (
            <div className="metric-grid four">
              <Metric label="Composite score" value={bias.score === null ? '--' : signed(bias.score, 2)} sub={bias.label} />
              <Metric label="Strategy tag" value={tag ? tag.label : '--'} small sub={tag?.note} />
              <Metric label="IV − RV spread" value={num(spread)} sub={`IV ${num(ivr.iv)} · RV ${num(ivr.rv)}`} />
              <Metric label="IV percentile" value={isNum(vol?.ivp) ? vol.ivp.toFixed(0) + '%' : '--'} sub={vol?.ivp_samples ? `of ${vol.ivp_samples} sessions` : ''} />
              <Metric label="1-SD expected move" value={straddle ? `±${grouped(straddle.expected_move, 0)} pts` : '--'}
                sub={straddle ? `${grouped(straddle.lower, 0)} to ${grouped(straddle.upper, 0)}` : ''} />
              <Metric label="Max pain" value={maxPain ? maxPain.toLocaleString('en-IN') : '--'} sub={mpDist === null ? '' : `spot ${pct(mpDist)} from max pain`} />
            </div>
          )}
          <div className="lookup-row" style={{ marginTop: 12 }}>
            <button type="button" className="btn primary" onClick={generateProposal} disabled={busy === 'gen' || !view}>
              {busy === 'gen' ? 'Checking…' : 'Generate NIFTY proposal'}
            </button>
            <button type="button" className="btn" onClick={() => onNavigate?.('trade')}>Open Trade tab</button>
            <span className="muted tiny">Uses the Day Trend bias ({bias.score === null ? 'none' : signed(bias.score, 2)}).</span>
          </div>
          {msg && <div className="muted tiny" style={{ marginTop: 8 }}>{msg}</div>}
        </div>
      </section>

      <div className="panel-grid">
        {/* 3. Risk and margin */}
        <section className="panel">
          <header className="panel-header">
            <span className="panel-title">Risk &amp; margin</span>
            {risk && (
              <button type="button" className={`badge ${risk.can_trade ? 'green' : 'red'}`}
                onClick={() => setCanTradeOpen((o) => !o)} style={{ cursor: 'pointer', border: 0 }}>
                {risk.can_trade ? 'CAN TRADE' : 'BLOCKED'}
              </button>
            )}
            {risk && !risk.can_trade && (
              <span className="muted tiny" title={risk.reason || ''} style={{ marginLeft: 8 }}>
                {risk.reason ? risk.reason.split('.')[0] : 'no reason given'}
              </span>
            )}
          </header>
          <div className="panel-body">
            {canTradeOpen && risk && (
              <div className="muted tiny" style={{ marginBottom: 10 }}>
                <div><strong>Reason:</strong> {risk.can_trade ? 'none, entries allowed' : risk.reason || 'blocked, no reason given'}</div>
                {blockedChecks.map((c, i) => (
                  <div key={i}>✗ {c.name || c.label || 'check'}{c.detail || c.message ? `: ${c.detail || c.message}` : ''}</div>
                ))}
                <div>Orders from Telegram or the Trade tab open at 09:25 IST and stop at 15:15 IST.</div>
              </div>
            )}
            <div className="metric-row">
              <Metric label="Intraday MTM" value={mtm === null ? '--' : formatINR(mtm)} valueTone={pnlClass(mtm)} sub="today, all Kite positions" />
              <Metric label="Monthly P&L" value={formatINR(s.monthly_pnl || 0)} valueTone={pnlClass(s.monthly_pnl)} />
            </div>
            <div className="metric-row">
              <Metric label="Available margin" value={isNum(avail) ? formatINR(avail) : '--'} sub="Kite funds" />
              <Metric label="Used margin" value={isNum(used) ? formatINR(used) : '--'}
                sub={usedPct === null ? '' : `${usedPct.toFixed(1)}% of used + available`} />
            </div>
            <div className="risk-block">
              <div className="metric-label">Drawdown</div>
              <div className="risk-track">
                <div className="risk-fill" style={{ width: `${Math.min((dd / 20) * 100, 100)}%`, background: ddColor }} />
              </div>
              <div className="risk-labels">
                <span>{dd.toFixed(1)}%</span><span>5%</span><span>10%</span><span className="red-text">20% MAX</span>
              </div>
            </div>
          </div>
        </section>

        {/* 4. Open positions and pending proposals */}
        <section className="panel">
          <header className="panel-header">
            <span className="panel-title">Open positions &amp; pending proposals</span>
            <span className={`badge ${entry.open ? 'green' : 'amber'}`}>{entry.badge}</span>
            {liveRisk?.summary && <span className="muted tiny">net delta {num(liveRisk.summary.net_delta_units, 0)} units</span>}
          </header>
          <div className="panel-body">
            {optionRows.length === 0 && otherRows.length === 0 ? (
              <div className="empty">No open positions{liveRisk ? '' : ' (connect Kite to see them)'}.</div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr><th>Leg</th><th>Qty</th><th>Avg</th><th>LTP</th><th>MTM</th><th>SL / target</th><th>Delta</th><th>Theta</th></tr>
                </thead>
                <tbody>
                  {optionRows.map((r) => (
                    <tr key={r.tradingsymbol}>
                      <td>{r.side} {r.strike} {r.type}</td>
                      <td>{r.quantity}</td>
                      <td>{num(r.average_price)}</td>
                      <td>{num(r.ltp)}</td>
                      <td className={pnlClass(r.pnl)}>{formatINR(r.pnl)}</td>
                      <td className="muted">not tracked</td>
                      <td>{num(r.delta_units, 1)}</td>
                      <td className="muted">n/a</td>
                    </tr>
                  ))}
                  {otherRows.map((r) => (
                    <tr key={r.tradingsymbol}>
                      <td>{r.side} {r.tradingsymbol}</td>
                      <td>{r.quantity}</td>
                      <td>--</td>
                      <td>--</td>
                      <td className={pnlClass(r.pnl)}>{formatINR(r.pnl)}</td>
                      <td className="muted">--</td>
                      <td>--</td>
                      <td className="muted">--</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            <div className="muted tiny" style={{ margin: '14px 0 6px' }}>Pending proposals</div>
            {pending.length === 0 ? (
              <div className="empty">None waiting for approval.</div>
            ) : (
              pending.map((p) => {
                const left = pendingLeft(p);
                return (
                  <div key={p.proposal_id} className="strategy-card" style={{ marginBottom: 8 }}>
                    <div className="strategy-name">{p.underlying} · {String(p.strategy || '').replace(/_/g, ' ')}</div>
                    <div className="muted tiny">
                      {(p.legs || []).map((l) => `${l.transaction_type} ${l.quantity} ${l.tradingsymbol}`).join(' · ')}
                    </div>
                    <div className="muted tiny">
                      max loss {formatINR(p.max_risk_inr || 0)} · expires in{' '}
                      <span className={left !== null && left <= 60 ? 'red-text' : ''}>{fmtCountdown(left)}</span>
                    </div>
                    <div className="lookup-row" style={{ marginTop: 6 }}>
                      <button type="button" className="btn primary small"
                        disabled={!entry.open || busy === p.proposal_id || (left !== null && left <= 0)}
                        title={entry.open ? '' : entry.badge}
                        onClick={() => decide(p.proposal_id, 'approve')}>Approve</button>
                      <button type="button" className="btn small" disabled={busy === p.proposal_id}
                        onClick={() => decide(p.proposal_id, 'reject')}>Reject</button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </section>
      </div>
    </div>
  );
}

function Metric({ label, value, sub, subTone = 'neutral', valueTone, small }) {
  return (
    <div className="metric">
      <div className="metric-label">{label}</div>
      <div className={`metric-value ${valueTone || ''} ${small ? 'small' : ''}`}>{value}</div>
      {sub !== undefined && <div className={`metric-sub ${subTone}`}>{sub}</div>}
    </div>
  );
}
