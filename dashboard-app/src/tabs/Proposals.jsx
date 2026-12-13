import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { formatINR } from '../format.js';
import { useStore } from '../store.jsx';
import { Btn, Metric } from '../components/ui.jsx';
import { regimeTag } from './DayTrend.jsx';

const UNDERLYINGS = ['NIFTY', 'BANKNIFTY', 'FINNIFTY', 'SENSEX'];
const BIAS_CONFLICT = 0.25; // a proposal against a bias this strong gets a warning

// Pre-trade regime banner: the latest Day Trend read, its strategy tag, and a warning when the
// proposed direction runs against the composite bias.
function RegimeBanner({ check }) {
  const [snap, setSnap] = useState(undefined); // undefined = loading, null = none recorded
  useEffect(() => {
    let alive = true;
    const pull = () =>
      api('/api/daytrend/latest')
        .then((d) => alive && setSnap(d?.latest || null))
        .catch(() => {});
    pull();
    const id = setInterval(pull, 30000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, []);

  if (snap === undefined) return null;
  if (!snap) {
    return (
      <section className="panel">
        <div className="muted">No Day Trend read recorded today. Open Day Trend to record one.</div>
      </section>
    );
  }
  const score = typeof snap.score === 'number' ? snap.score : null;
  const spread = typeof snap.iv_rv_spread === 'number' ? snap.iv_rv_spread : null;
  const tag = regimeTag(score, spread);
  const ageMin = Math.round((Date.now() - new Date(snap.at).getTime()) / 60000);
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
          value={score === null ? '--' : (score > 0 ? '+' : '') + score.toFixed(2)}
          sub={snap.label}
        />
        <Metric
          label="Strategy tag"
          value={tag ? tag.label : '--'}
          valueTone={tag ? tag.tone : 'dim'}
          small
          sub={tag ? tag.note : 'needs bias and IV - RV'}
        />
        <Metric label="Regime" value={snap.regime_label || '--'} small sub={snap.vix ? `India VIX ${snap.vix.toFixed(2)}` : ''} />
        <Metric
          label="Proposed direction"
          value={dir ? dir.toUpperCase() : '--'}
          sub={dir ? '' : 'run the check to see it'}
        />
      </div>
      {conflict && (
        <div className="red-text">
          Warning: the proposed {dir} trade runs against the day's {score > 0 ? '+' : ''}{score.toFixed(2)} bias.
          Check before approving.
        </div>
      )}
    </section>
  );
}

// Approve places real orders on Kite, so it keeps the old confirmation prompt.
export default function Proposals() {
  const { log } = useStore();
  const [underlying, setUnderlying] = useState('NIFTY');
  const [check, setCheck] = useState(null); // { loading } | { result } | { error }
  const [sizer, setSizer] = useState({ premium: '100', vix: '14' });
  const [sizeResult, setSizeResult] = useState(null);
  const [sizeError, setSizeError] = useState('');
  const [proposals, setProposals] = useState([]);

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

  async function runCheck() {
    setCheck({ loading: true });
    try {
      const { expiry } = await api(`/api/engine/nearest-expiry?underlying=${underlying}`);
      if (!expiry) throw new Error('No live expiry for ' + underlying);
      const result = await api(`/api/engine/suggest?underlying=${underlying}&expiry=${expiry}`);
      setCheck({ result, underlying, expiry });
    } catch (e) {
      setCheck({ error: e.message });
    }
  }

  async function calcSize() {
    setSizeError('');
    try {
      const data = await api(
        `/api/risk/position-size?premium_per_lot=${sizer.premium}&lot_size=25&strategy=short_strangle&vix=${sizer.vix}`
      );
      setSizeResult(data);
    } catch (e) {
      setSizeResult(null);
      setSizeError(e.message);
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
                <select className="input" value={underlying} onChange={(e) => setUnderlying(e.target.value)}>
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

        <section className="panel">
          <header className="panel-header">
            <span className="panel-title">Position Sizer</span>
          </header>
          <div className="panel-body">
            <label className="field">
              <span className="field-label">Premium / Lot</span>
              <input type="number" className="input wide" value={sizer.premium}
                onChange={(e) => setSizer({ ...sizer, premium: e.target.value })} />
            </label>
            <label className="field">
              <span className="field-label">VIX</span>
              <input type="number" step="0.5" className="input wide" value={sizer.vix}
                onChange={(e) => setSizer({ ...sizer, vix: e.target.value })} />
            </label>
            <button type="button" className="btn primary" onClick={calcSize}>Calculate</button>
            {sizeError && <div className="red-text">{sizeError}</div>}
            {sizeResult && (
              <div className="metric-row">
                <div className="metric">
                  <div className="metric-label">Max Lots</div>
                  <div className="metric-value amber">{sizeResult.max_lots || sizeResult.lots || '--'}</div>
                </div>
                <div className="metric">
                  <div className="metric-label">Risk / Lot</div>
                  <div className="metric-value">{formatINR(sizeResult.risk_per_lot || 0)}</div>
                </div>
              </div>
            )}
          </div>
        </section>
      </div>

      <section className="panel">
        <header className="panel-header">
          <span className="panel-title">Pending Proposals</span>
          <button type="button" className="btn small" onClick={loadProposals}>Refresh</button>
        </header>
        <div className="panel-body">
          {proposals.length === 0 ? (
            <div className="empty">No proposals</div>
          ) : (
            proposals.map((p) => (
              <ProposalCard key={p.proposal_id} p={p} onApprove={approve} onReject={reject} />
            ))
          )}
        </div>
      </section>
    </div>
  );
}

function ProposalCard({ p, onApprove, onReject }) {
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
      </div>
      {p.error && <div className="red-text small-text">{'⚠'} {p.error}</div>}
      {p.status === 'pending' && (
        <div className="proposal-actions">
          <Btn tone="green" onClick={() => onApprove(p.proposal_id)}>{'\u2713'} Approve &amp; Execute</Btn>
          <Btn tone="red" onClick={() => onReject(p.proposal_id)}>{'\u2717'} Reject</Btn>
        </div>
      )}
    </div>
  );
}
