import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { formatINR, pnlClass } from '../format.js';

const REFRESH_MS = 30000;
const DEFAULT_VIX = 14;
const QUICK_VIX = [
  { label: 'Low', vix: 11 },
  { label: 'Normal', vix: 15 },
  { label: 'High', vix: 20 },
  { label: 'Extreme', vix: 28 },
];
const REGIME_BADGE = { low: 'green', normal: 'blue', high: 'amber', extreme: 'red' };

// Market state in IST: NSE cash session is 09:15-15:30 on weekdays.
function marketState(now) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    hourCycle: 'h23',
    hour: '2-digit',
    minute: '2-digit',
    weekday: 'short',
  }).formatToParts(now);
  const get = (type) => parts.find((p) => p.type === type)?.value;
  const isWeekday = !['Sat', 'Sun'].includes(get('weekday'));
  const mins = Number(get('hour')) * 60 + Number(get('minute'));
  if (isWeekday && mins >= 555 && mins <= 930) return { label: 'OPEN', tone: 'up', sub: 'Market hours' };
  if (isWeekday && mins < 555) return { label: 'PRE-MKT', tone: 'amber', sub: 'Opens at 09:15' };
  return { label: 'CLOSED', tone: 'neutral', sub: isWeekday ? 'After hours' : 'Weekend' };
}

function changeText(pct) {
  return (pct >= 0 ? '+' : '') + pct.toFixed(2) + '%';
}

export default function Overview() {
  const { kite } = useStore();
  const authed = kite.authenticated;
  const [now, setNow] = useState(() => new Date());
  const [live, setLive] = useState({ nifty: null, bnf: null, niftyChg: 0, bnfChg: 0 });
  const [vixText, setVixText] = useState('--');
  const [regime, setRegime] = useState(null); // { name, desc }
  const [risk, setRisk] = useState(null);
  const [vixInput, setVixInput] = useState(String(DEFAULT_VIX));
  const [strategies, setStrategies] = useState([]);
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState('');

  const loadRisk = useCallback(async () => {
    try {
      setRisk(await api('/api/risk'));
    } catch {
      // Keep the last good value.
    }
  }, []);

  const lookup = useCallback(async (vix) => {
    try {
      const data = await api(`/api/strategy/for-regime?vix=${vix}`);
      const r = data.regime || {};
      setRegime({ name: r.regime || 'normal', desc: r.notes || `VIX: ${vix}` });
      setVixText(vix.toFixed(1));
      setStrategies(data.strategies || []);
      setError('');
    } catch (e) {
      setError('Strategy lookup failed: ' + e.message);
    }
  }, []);

  const refreshLive = useCallback(async () => {
    if (!authed) return; // Live data needs a Kite login.
    try {
      const d = await api('/api/live/snapshot');
      const vix = d.india_vix || 0;
      if (!vix) return; // Not connected to Kite: nothing live to show.
      setLive({
        nifty: d.nifty_spot || 0,
        bnf: d.banknifty_spot || 0,
        niftyChg: d.nifty_change_pct || 0,
        bnfChg: d.banknifty_change_pct || 0,
      });
      setVixText(vix.toFixed(2));
      const name = vix < 13 ? 'low' : vix < 18 ? 'normal' : vix < 25 ? 'high' : 'extreme';
      setRegime({ name, desc: `VIX: ${vix.toFixed(2)}` });
    } catch {
      // Not connected: leave the panels as they are.
    }
  }, [authed]);

  // First load, then refresh every 30 seconds.
  useEffect(() => {
    loadRisk();
    lookup(DEFAULT_VIX);
    refreshLive();
    const id = setInterval(() => {
      refreshLive();
      loadRisk();
    }, REFRESH_MS);
    return () => clearInterval(id);
  }, [loadRisk, lookup, refreshLive]);

  // Clock for the market-hours tile.
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);

  function analyze(vix) {
    setVixInput(String(vix));
    lookup(vix);
  }

  async function showDetail(name) {
    try {
      setDetail({ name, data: await api(`/api/strategy/${encodeURIComponent(name)}`) });
    } catch (e) {
      setDetail({ name, error: e.message });
    }
  }

  const market = marketState(now);
  const s = risk?.state || {};
  const dd = s.drawdown_pct || 0;
  const ddColor = dd < 5 ? 'var(--green)' : dd < 10 ? 'var(--amber)' : 'var(--red)';
  const regimeName = regime?.name ?? 'normal';

  return (
    <div className="overview">
      <div className={`regime-bar regime-${regimeName}`}>
        <span className="regime-label">{regime ? `${regimeName.toUpperCase()} VOL` : '--'}</span>
        <span className="regime-desc">
          {regime?.desc ?? 'Enter market data or connect Kite for live regime'}
        </span>
      </div>

      <div className="metric-grid">
        <Metric label="India VIX" value={vixText}
          sub={regime ? `${regimeName.toUpperCase()} regime` : 'Awaiting data'}
          subTone={regime ? ({ low: 'up', high: 'amber', extreme: 'down' }[regimeName] || 'neutral') : 'neutral'} />
        <Metric label="Nifty 50"
          value={live.nifty == null ? '--' : live.nifty.toLocaleString('en-IN')}
          sub={live.nifty == null ? '--' : changeText(live.niftyChg)}
          subTone={pnlClass(live.niftyChg)} />
        <Metric label="Bank Nifty"
          value={live.bnf == null ? '--' : live.bnf.toLocaleString('en-IN')}
          sub={live.bnf == null ? '--' : changeText(live.bnfChg)}
          subTone={pnlClass(live.bnfChg)} />
        <Metric label="Market Hours" value={market.label}
          valueTone={market.tone} sub={market.sub}
          subTone={market.tone === 'amber' ? 'amber' : 'neutral'} />
      </div>

      <div className="panel-grid">
        <section className="panel">
          <header className="panel-header">
            <span className="panel-title">Risk Dashboard</span>
            {risk && (
              <span className={`badge ${risk.can_trade ? 'green' : 'red'}`}>
                {risk.can_trade ? 'OK' : risk.reason || 'BLOCKED'}
              </span>
            )}
          </header>
          <div className="panel-body">
            <div className="metric-row">
              <Metric label="Daily P&L" value={formatINR(s.daily_pnl || 0)} valueTone={pnlClass(s.daily_pnl)} />
              <Metric label="Weekly P&L" value={formatINR(s.weekly_pnl || 0)} valueTone={pnlClass(s.weekly_pnl)} />
              <Metric label="Monthly P&L" value={formatINR(s.monthly_pnl || 0)} valueTone={pnlClass(s.monthly_pnl)} />
            </div>
            <div className="risk-block">
              <div className="metric-label">Drawdown</div>
              <div className="risk-track">
                <div className="risk-fill" style={{ width: `${Math.min((dd / 20) * 100, 100)}%`, background: ddColor }} />
              </div>
              <div className="risk-labels">
                <span>{dd.toFixed(1)}%</span>
                <span>5%</span>
                <span>10%</span>
                <span className="red-text">20% MAX</span>
              </div>
            </div>
            <div className="metric-row">
              <Metric label="Open Positions" value={s.open_positions || 0} />
              <Metric label="Can Trade"
                value={risk ? (risk.can_trade ? 'YES' : 'BLOCKED') : '--'}
                valueTone={risk ? (risk.can_trade ? 'up' : 'down') : 'neutral'}
                small />
            </div>
          </div>
        </section>

        <section className="panel">
          <header className="panel-header">
            <span className="panel-title">Suggested Strategies</span>
            <span className={`badge ${REGIME_BADGE[regimeName] || 'blue'}`}>{regimeName.toUpperCase()}</span>
          </header>
          <div className="panel-body">
            {strategies.length === 0 ? (
              <div className="empty">{error || 'Set VIX level to see strategies'}</div>
            ) : (
              strategies.map((raw) => {
                const st = typeof raw === 'string' ? { name: raw } : raw;
                const name = st.name || raw;
                return (
                  <button type="button" className="strategy-card" key={name} onClick={() => showDetail(name)}>
                    <div className="strategy-name">{String(name).replace(/_/g, ' ').toUpperCase()}</div>
                    <div className="strategy-desc">{st.description || st.edge || ''}</div>
                    <div className="tags">
                      {st.direction && <span className="tag">{st.direction}</span>}
                      {st.max_lots && <span className="tag">Max {st.max_lots} lots</span>}
                      {(st.instruments || []).map((i) => <span className="tag" key={i}>{i}</span>)}
                    </div>
                  </button>
                );
              })
            )}
            {detail && (
              <pre className="detail">
                {detail.error ? `${detail.name}: ${detail.error}` : JSON.stringify(detail.data, null, 2).slice(0, 1200)}
              </pre>
            )}
          </div>
        </section>
      </div>

      <section className="panel">
        <header className="panel-header">
          <span className="panel-title">Strategy Lookup</span>
        </header>
        <div className="panel-body lookup-row">
          <label className="field">
            <span className="field-label">VIX Level</span>
            <input type="number" className="input" value={vixInput} step="0.5" min="8" max="50"
              onChange={(e) => setVixInput(e.target.value)} />
          </label>
          <button type="button" className="btn primary" onClick={() => analyze(parseFloat(vixInput) || DEFAULT_VIX)}>
            Analyze
          </button>
          <div className="field">
            <span className="field-label">Quick Set</span>
            <div className="quick">
              {QUICK_VIX.map((q) => (
                <button type="button" className="btn small" key={q.label} onClick={() => analyze(q.vix)}>
                  {q.label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </section>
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
