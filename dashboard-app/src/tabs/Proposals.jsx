import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { formatINR } from '../format.js';
import { useStore } from '../store.jsx';
import { Btn, Metric } from '../components/ui.jsx';
import { regimeTag, biasOf } from './DayTrend.jsx';
import { useRegimeView } from '../dayTrendView.js';
import { isNum, pctText, spotVsMaxPain, ivRv } from '../levels.js';
import { fixed, grouped, signed } from '../numfmt.js';

const UNDERLYINGS = ['NIFTY', 'BANKNIFTY', 'FINNIFTY', 'SENSEX'];
const AUTO = 'AUTO';
// Today's date in India, as YYYY-MM-DD, for the history filter.
const istToday = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata' }).format(new Date());
const ACTIVE_STATUS = 'pending';
const BIAS_CONFLICT = 0.25; // a proposal against a bias this strong gets a warning

// Pre-trade regime banner: the latest Day Trend read, its strategy tag, and a warning when the
// proposed direction runs against the composite bias.
function RegimeBanner({ check }) {
  // The saved Day Trend view, refreshed on mount, every 30 s and on Sync all. Same numbers as Day Trend.
  const rv = useRegimeView();
  const [opt, setOpt] = useState(null); // stored chain reading: max pain
  const [spotNow, setSpotNow] = useState(null); // live NIFTY spot, same as Dashboard
  const [alert, setAlert] = useState(null); // gamma / expiry alert
  const [event, setEvent] = useState(null); // Tier-1 macro event risk
  useEffect(() => {
    let alive = true;
    const pull = () => {
      api('/api/catalysts/flag')
        .then((d) => alive && setEvent(d || null))
        .catch(() => {});
      api('/api/market/option-context')
        .then((d) => alive && setOpt(d || null))
        .catch(() => {});
      api('/api/live/snapshot')
        .then((d) => alive && setSpotNow(d?.nifty_spot > 0 ? d.nifty_spot : null))
        .catch(() => {});
      api('/api/expiry/status')
        .then((d) => alive && setAlert(d?.alert || null))
        .catch(() => {});
    };
    pull();
    const id = setInterval(pull, 30000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, []);

  if (!rv.loaded) return null;
  if (!rv.view) {
    return (
      <section className="panel">
        <div className="muted">No Day Trend read recorded today. Open Day Trend to record one.</div>
      </section>
    );
  }
  const score = rv.score;
  const tag = rv.tag;
  const ageMin = rv.ageMin ?? 0;
  const regimeLabel = rv.view.regime?.label || '--';
  const vixNow = rv.view.context?.vix;
  const liveChain = opt?.live || null;
  const mpPct = spotVsMaxPain(spotNow, liveChain?.max_pain);
  const dir = check?.result?.direction;
  const conflict =
    score !== null &&
    ((dir === 'bullish' && score <= -BIAS_CONFLICT) || (dir === 'bearish' && score >= BIAS_CONFLICT));

  return (
    <section className="panel">
      <header className="panel-header">
        <span className="panel-title">Regime</span>
        <span className="muted tiny">
          Read {ageMin} min ago{ageMin > 5 ? ' · stale, open Day Trend to refresh' : ''}
        </span>
      </header>
      <div className="metric-grid four">
        <Metric
          label="Composite score"
          value={signed(score, 2)}
          sub={rv.bias?.label}
        />
        <Metric
          label="Strategy tag"
          value={tag ? tag.label : '--'}
          valueTone={tag ? tag.tone : 'dim'}
          small
          sub={tag ? tag.note : 'needs bias and IV - RV'}
        />
        <Metric label="Regime" value={regimeLabel} small sub={isNum(vixNow) ? `India VIX ${fixed(vixNow, 2)}` : ''} />
        <Metric
          label="Proposed direction"
          value={dir ? dir.toUpperCase() + (check?.underlying ? ' · ' + check.underlying : '') : '--'}
          sub={check?.auto ? (check.autoNote || 'auto-picked index') : (dir ? '' : 'run the check to see it')}
        />
      </div>
      {mpPct !== null && (
        <div className="muted tiny">
          Spot vs max pain {pctText(mpPct)} · max pain {grouped(liveChain.max_pain, 0)} · chain {liveChain.ts?.slice(11, 16)}
        </div>
      )}
      {conflict && (
        <div className="red-text">
          Warning: the proposed {dir} trade runs against the day's {signed(score, 2)} bias.
          Check before approving.
        </div>
      )}
      {event?.high_event_risk && (
        <div>
          <span className="badge red">HIGH EVENT RISK · IV CRUSH / GAP WARNING</span>{' '}
          <span className="muted tiny">
            {event.events.map((e) => `${e.kind} in ${e.hours_away}h`).join(' · ')}
          </span>
          <div className="red-text">
            Macro event within 24 hours. Switch naked short strangles to defined-risk iron condors, or cut lot size
            by 50%.
          </div>
        </div>
      )}
      {alert?.active && (
        <div className="red-text">
          Gamma / expiry alert: {alert.reasons.join('; ')}. Pinning and wall breaks raise risk near expiry.
        </div>
      )}
    </section>
  );
}

// Volatility-adjusted lot size: risk budget over the 1-SD move, halved on VIX above 16 or NO-TRADE / CHOP.
// Advisory only. Capital defaults to the account's available margin, so check it.
function VolSizer() {
  const [capital, setCapital] = useState('');
  const [risk, setRisk] = useState('1');
  const [lot, setLot] = useState('75');
  const [res, setRes] = useState(null);
  const [err, setErr] = useState('');

  useEffect(() => {
    api('/api/account')
      .then((d) => d?.account_value && setCapital(String(Math.round(d.account_value))))
      .catch(() => {});
  }, []);

  async function calc() {
    setErr('');
    try {
      const [vol, dt] = await Promise.all([api('/api/volatility/edge'), api('/api/day-trend').catch(() => null)]);
      const q = new URLSearchParams({ capital, risk_pct: risk, lot_size: lot });
      const em = vol?.straddle?.expected_move;
      q.set('expected_move', em ?? 0);
      if (typeof vol?.iv === 'number') q.set('vix', vol.iv);
      const dtBias = dt?.view ? biasOf(dt.view.factors || []).score : null;
      const tagObj = regimeTag(dtBias, ivRv(vol?.iv, vol?.rv30).spread);
      const tag = tagObj ? tagObj.label : null;
      if (tag) q.set('regime_tag', tag);
      const r = await api(`/api/risk/vol-size?${q}`);
      setRes({ ...r, tag, vix: vol?.iv });
    } catch (e) {
      setRes(null);
      setErr(e.message);
    }
  }

  return (
    <section className="panel">
      <header className="panel-header">
        <span className="panel-title">Volatility-adjusted size</span>
      </header>
      <div className="panel-body">
        <label className="field">
          <span className="field-label">Capital (₹)</span>
          <input
            type="text"
            inputMode="numeric"
            className="input wide"
            value={capital ? grouped(Number(capital), 0) : ''}
            onChange={(e) => setCapital(e.target.value.replace(/[^0-9.]/g, ''))}
          />
        </label>
        <label className="field">
          <span className="field-label">Risk per trade (%)</span>
          <select className="input wide" value={risk} onChange={(e) => setRisk(e.target.value)}>
            <option value="1">1%</option>
            <option value="2">2%</option>
          </select>
        </label>
        <label className="field">
          <span className="field-label">Lot size (check NSE)</span>
          <input type="number" className="input wide" value={lot} onChange={(e) => setLot(e.target.value)} />
        </label>
        <button type="button" className="btn primary" onClick={calc}>Calculate</button>
        {err && <div className="red-text">{err}</div>}
        {res && !res.error && (
          <>
            <div className="metric-row">
              <div className="metric">
                <div className="metric-label">Lots</div>
                <div className="metric-value amber">{res.lots}</div>
              </div>
              <div className="metric">
                <div className="metric-label">Before scaling</div>
                <div className="metric-value">{res.base_lots}</div>
              </div>
              <div className="metric">
                <div className="metric-label">Risk budget</div>
                <div className="metric-value">{formatINR(res.risk_budget)}</div>
              </div>
              <div className="metric">
                <div className="metric-label">1-SD risk / lot</div>
                <div className="metric-value">{formatINR(res.risk_per_lot)}</div>
              </div>
            </div>
            <div className="muted tiny">
              1-SD move ±{grouped(res.expected_move, 0)} pts · VIX {fixed(res.vix, 2)} ·
              regime {res.tag || 'not recorded'}
            </div>
            {res.lots === 0 && (
              <div className="red-text">
                One lot's 1-SD risk is above the budget. Raise capital or the risk %, or skip the trade.
              </div>
            )}
            {(res.notes || []).map((n) => (
              <div key={n} className="amber tiny">{n}</div>
            ))}
          </>
        )}
        {res?.error && <div className="red-text">{res.error}</div>}
      </div>
    </section>
  );
}

// Approve places real orders on Kite, so it keeps the old confirmation prompt.
export default function Proposals() {
  const { log } = useStore();
  const [underlying, setUnderlying] = useState(AUTO);
  const [check, setCheck] = useState(null); // { loading } | { result } | { error }
  const [proposals, setProposals] = useState([]);
  const [showOlder, setShowOlder] = useState(false);

  const loadProposals = useCallback(async () => {
    try {
      const data = await api('/api/trade/proposals');
      setProposals(data || []);
    } catch {
      // Keep the last list on screen.
    }
  }, []);

  useEffect(() => {
    loadProposals();
  }, [loadProposals]);

  // Run the rules check as soon as the tab opens, so the preview (and the auto-picked index) is already there.
  useEffect(() => {
    runCheck();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function runCheck() {
    setCheck({ loading: true });
    try {
      // Same saved Day Trend view the banner reads, so the check and the banner agree.
      const dt = await api('/api/day-trend').catch(() => null);
      const bias = dt?.view ? biasOf(dt.view.factors || []).score : null;
      const biasQ = bias === null ? '' : `&bias=${bias}`;
      // Auto: the index the selection rule picks for this bias (bullish strongest, bearish weakest, neutral highest IV - RV).
      let picked = underlying;
      let autoNote = '';
      if (underlying === AUTO) {
        const auto = await api(`/api/engine/auto-index${bias === null ? '' : `?bias=${bias}`}`);
        picked = auto.index || 'NIFTY';
        autoNote = auto.note || '';
      }
      const { expiry } = await api(`/api/engine/nearest-expiry?underlying=${picked}`);
      if (!expiry) throw new Error('No live expiry for ' + picked);
      const result = await api(`/api/engine/suggest?underlying=${picked}&expiry=${expiry}${biasQ}`);
      setCheck({ result, underlying: picked, expiry, auto: underlying === AUTO, autoNote });
    } catch (e) {
      setCheck({ error: e.message });
    }
  }

  const result = check?.result;

  async function createProposal() {
    if (!check?.result || check.result.verdict !== 'SUGGEST') return;
    try {
      const p = await api(
        `/api/engine/propose?underlying=${check.underlying}&expiry=${check.expiry}`,
        { method: 'POST' }
      );
      log('Proposal created: ' + (p.proposal_id || ''), 'success');
      setCheck((c) => ({ ...c, result: { ...c.result, verdict: 'CREATED' } }));
      loadProposals();
    } catch (e) {
      log('Proposal failed: ' + e.message, 'error');
    }
  }

  async function approve(id) {
    if (!window.confirm('CONFIRM: This will place REAL orders on Kite. Proceed?')) return;
    try {
      const d = await api('/api/trade/approve/' + id, { method: 'POST', body: { emotion: 'calm' } });
      log(`Trade APPROVED: ${d.placed?.length || 0} orders placed`, 'success');
      loadProposals();
    } catch (e) {
      log('Approve failed: ' + e.message, 'error');
    }
  }

  async function reject(id) {
    try {
      await api('/api/trade/reject/' + id, { method: 'POST' });
      log(`Proposal ${id} rejected`, 'warn');
      loadProposals();
    } catch {
      // The console shows the error.
    }
  }

  return (
    <div className="proposals">
      <RegimeBanner check={check} />
      <div className="panel-grid wide-left">
        <section className="panel">
          <header className="panel-header">
            <span className="panel-title">Today's Trade</span>
          </header>
          <div className="panel-body">
            <ol className="flow-steps">
              <li><b>Check rules</b>: the engine scores today's setup against your checklist.</li>
              <li><b>Create proposal</b>: only enabled when the rules say SUGGEST.</li>
              <li><b>Approve</b>: below, or on Telegram. Nothing is placed before you approve.</li>
            </ol>

            <div className="lookup-row">
              <label className="field">
                <span className="field-label">Underlying</span>
                <select className="input" style={{ minWidth: 210 }} value={underlying} onChange={(e) => setUnderlying(e.target.value)}>
                  <option value={AUTO}>Auto (Best Index)</option>
                  {UNDERLYINGS.map((u) => <option key={u} value={u}>{u}</option>)}
                </select>
              </label>
              <button type="button" className="btn primary" onClick={runCheck} disabled={check?.loading}>
                1. Check rules
              </button>
            </div>

            {check?.loading && <div className="muted">Checking rules...</div>}
            {check?.error && <div className="red-text">Check failed: {check.error}</div>}
            {result && (
              <div className="check-result">
                <div>
                  <b>Verdict: {result.verdict}</b>
                  {result.reason && <> &middot; {result.reason}</>}
                </div>
                {result.economics && (
                  <div className="trade-fields">
                    <div><span className="muted">Est. fees:</span> {formatINR(result.economics.est_fees)}</div>
                    <div><span className="muted">Net max profit:</span> {formatINR(result.economics.net_max_profit)}</div>
                    <div><span className="muted">Net R:R:</span> {result.economics.net_rr}</div>
                  </div>
                )}
                {result.conviction && (
                  <div>
                    <span className="muted">Conviction:</span> <b>{result.conviction.tier}</b> · risk {result.conviction.risk_pct.toFixed(2)}% of capital
                    <span className="muted"> (bias {result.conviction.bias}, {result.conviction.dte} DTE, IV-RV {result.conviction.iv_rv}, {result.conviction.aligned_factors} factors)</span>
                  </div>
                )}
                {result.trade && (
                  <div className="trade-fields">
                    {Object.entries(result.trade)
                      .filter(([, v]) => v === null || typeof v !== 'object')
                      .map(([k, v]) => (
                        <div key={k}><span className="muted">{k}:</span> {String(v ?? '')}</div>
                      ))}
                  </div>
                )}
                {(result.checklist || []).length > 0 && (
                  <table className="data-table">
                    <tbody>
                      {result.checklist.map((c, i) => (
                        <tr key={i}>
                          <td>{c.passed === true ? '✓' : c.passed === false ? '✗' : '–'}</td>
                          <td>
                            {c.name}
                            {c.hard && <span className="muted"> (hard)</span>}
                          </td>
                          <td className="num">{c.value ?? ''}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                {result.verdict === 'SUGGEST' && (
                  <div>
                    <Btn tone="amber" onClick={createProposal}>2. Create proposal</Btn>
                  </div>
                )}
              </div>
            )}
          </div>
        </section>

        <VolSizer />

      </div>

      {(() => {
        // Active: pending and not past its approval window. Everything else is history.
        const isActive = (p) => p.status === ACTIVE_STATUS && !(typeof p.ttl_remaining_sec === 'number' && p.ttl_remaining_sec <= 0);
        const active = proposals.filter(isActive);
        const history = proposals.filter((p) => !isActive(p));
        const today = istToday();
        const recent = history.filter((p) => String(p.timestamp || '').slice(0, 10) === today);
        const older = history.length - recent.length;
        return (
          <>
            <section className="panel">
              <header className="panel-header">
                <span className="panel-title">Pending Proposals</span>
                <button type="button" className="btn small" onClick={loadProposals}>Refresh</button>
              </header>
              <div className="panel-body">
                {active.length === 0 ? (
                  <div className="empty">No active proposals</div>
                ) : (
                  active.map((p) => (
                    <ProposalCard key={p.proposal_id} p={p} onApprove={approve} onReject={reject} />
                  ))
                )}
              </div>
            </section>
            <details className="panel" style={{ marginTop: 12 }}>
              <summary className="panel-header" style={{ cursor: 'pointer' }}>
                <span className="panel-title">Proposal History ({history.length})</span>
              </summary>
              <div className="panel-body">
                {recent.length === 0 && <div className="empty">Nothing from today.</div>}
                {recent.map((p) => (
                  <ProposalCard key={p.proposal_id} p={p} readOnly />
                ))}
                {older > 0 && (
                  <button type="button" className="btn small" onClick={() => setShowOlder((v) => !v)}>
                    {showOlder ? 'Hide' : 'Show'} {older} older
                  </button>
                )}
                {showOlder && history.filter((p) => !recent.includes(p)).map((p) => (
                  <ProposalCard key={p.proposal_id} p={p} readOnly />
                ))}
              </div>
            </details>
          </>
        );
      })()}
    </div>
  );
}

function ProposalCard({ p, onApprove, onReject, readOnly = false }) {
  const badge = { pending: 'amber', placed: 'green', rejected: 'red' }[p.status] || 'blue';
  return (
    <div className="proposal-card">
      <div className="proposal-header">
        <div>
          <span className="amber strategy-title">{(p.strategy || '').replace(/_/g, ' ').toUpperCase()}</span>
          <span className="muted"> {p.underlying}</span>
        </div>
        <div>
          <span className="muted mono">#{p.proposal_id}</span>
          <span className={`badge ${badge}`}>{(p.status || '').toUpperCase()}</span>
        </div>
      </div>
      <div className="legs">
        {(p.legs || []).map((l, i) => (
          <div key={i} className={`leg ${l.transaction_type === 'SELL' ? 'sell' : 'buy'}`}>
            <b>{l.transaction_type}</b> {l.tradingsymbol}
            <br />
            Qty: {l.quantity} @ {'₹'}{l.price}
          </div>
        ))}
      </div>
      <div className="metric-row">
        <div className="metric">
          <div className="metric-label">Max Risk</div>
          <div className="metric-value down small">{formatINR(p.max_risk_inr)}</div>
        </div>
        <div className="metric">
          <div className="metric-label">Premium</div>
          <div className="metric-value up small">{formatINR(p.premium_collected)}</div>
        </div>
        <div className="metric">
          <div className="metric-label">Checklist</div>
          <div className={`metric-value small ${p.checklist_passed ? 'up' : 'down'}`}>
            {p.checklist_passed ? 'PASS' : 'FAIL'}
          </div>
        </div>
        <div className="metric">
          <div className="metric-label">Est. fees</div>
          <div className="metric-value small">{formatINR(p.est_fees)}</div>
        </div>
        <div className="metric">
          <div className="metric-label">Net max profit</div>
          <div className="metric-value up small">{formatINR(p.net_max_profit)}</div>
        </div>
        {p.conviction_tier && (
          <div className="metric">
            <div className="metric-label">Conviction</div>
            <div className="metric-value small">{p.conviction_tier} · {Number(p.risk_pct).toFixed(2)}%</div>
          </div>
        )}
      </div>
      {p.error && <div className="red-text small-text">{'⚠'} {p.error}</div>}
      {p.status === 'pending' && !readOnly && (
        <div className="proposal-actions">
          <Btn tone="green" onClick={() => onApprove(p.proposal_id)}>{'\u2713'} Approve &amp; Execute</Btn>
          <Btn tone="red" onClick={() => onReject(p.proposal_id)}>{'\u2717'} Reject</Btn>
        </div>
      )}
    </div>
  );
}
