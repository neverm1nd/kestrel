import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel, Btn, Select } from '../components/ui.jsx';
import { fixed } from '../numfmt.js';
import { fmtDate } from '../dates.js';

const FEATURE_LABELS = {
  log_vix: 'VIX (log)',
  log_rv10: '10-day realised vol (log)',
  gap_z: 'opening gap (z-score)',
  abs_gap_z: 'gap size (z-score)',
};
const featureLabel = (k) => FEATURE_LABELS[k] || String(k).replace(/_/g, ' ');
const modelLabel = (m) => (!m || m === 'vix' ? 'VIX-based' : String(m).replace(/_/g, ' '));

// Read-only: frequencies from the strike model. Not trade signals.
const SYMBOLS = [['NIFTY', 'NIFTY'], ['SENSEX', 'SENSEX']];
const ENTRIES = [
  ['open', 'Expiry-day morning (enter at the open)'],
  ['close', 'Day before expiry (enter at the close)'],
];
const NAMES = {
  us_z: 'US markets', abs_us_z: 'US markets', nasdaq_z: 'Nasdaq', asia_z: 'Asian markets',
  rs5: 'India vs US relative strength', rs20: 'India vs US relative strength', fii_net: 'FII positions',
  fii_chg5: 'FII positions', is_expiry: 'expiry calendar', dte: 'expiry calendar',
};

export function oddsPct(p) {
  if (typeof p !== 'number' || !isFinite(p)) return '';
  if (p < 0.001) return '<0.1%';
  return (p * 100).toFixed(p < 0.1 ? 1 : 0) + '%';
}

const num = (v) => (typeof v === 'number' && isFinite(v) ? fixed(v, 2) : '—');

export default function StrikeOdds() {
  const [latest, setLatest] = useState(null);
  const [live, setLive] = useState(null);
  const [symbol, setSymbol] = useState('NIFTY');
  const [entry, setEntry] = useState('open');
  const [note, setNote] = useState('');

  async function load() {
    try {
      setLatest(await api('/api/prob/latest'));
    } catch (e) {
      setLatest({ available: false, hint: e.message });
    }
    setLive(null);
  }

  useEffect(() => {
    load();
  }, []);

  // A new index or entry clears the live price, as in the old dashboard.
  function pick(setter) {
    return (v) => {
      setter(v);
      setLive(null);
    };
  }

  async function recomputeLive() {
    setNote('Fetching live price...');
    try {
      setLive(await api(`/api/prob/live?symbol=${symbol}&entry=${entry}`));
      setNote('');
    } catch (e) {
      setLive(null);
      setNote(e.message);
    }
  }

  return (
    <div className="stack">
      <div className="toolbar wrap">
        <Select value={symbol} onChange={pick(setSymbol)} options={SYMBOLS} className="input small-input" />
        <Select value={entry} onChange={pick(setEntry)} options={ENTRIES} className="input" />
        <Btn tone="amber" onClick={recomputeLive}>{'⚡'} Recompute with live price</Btn>
        <Btn onClick={load}>{'↻'} Reload</Btn>
        <span className="muted tiny">{note}</span>
      </div>

      <OddsBody latest={latest} live={live} symbol={symbol} entry={entry} />
    </div>
  );
}

function OddsBody({ latest, live, symbol, entry }) {
  if (!latest) return <div className="muted">Loading...</div>;
  if (!latest.available) {
    return (
      <Panel>
        <div className="muted">
          No model output yet. {latest.hint || 'Run: python scripts\\run_prob_model.py'}
        </div>
      </Panel>
    );
  }
  const info = ((latest.symbols || {})[symbol] || {})[entry];
  if (!info) {
    return (
      <Panel>
        <div className="muted">No results for this index.</div>
      </Panel>
    );
  }
  const useLive = live && live.symbol === symbol && live.entry === entry;
  const rows = useLive ? live.table : info.table;
  const price = useLive ? live.entry_price : info.entry_price;
  const features = useLive ? live.features : info.features || [];

  const extra = [...new Set((info.extra_tested || []).map((f) => NAMES[f] || f))];
  const extraText = extra.length ? extra.join(', ') : 'extra inputs';
  const cal = (info.calibration || []).filter((r) => r.count >= 100);

  return (
    <>
      <Panel>
        <div>
          <b>{symbol}</b> · {info.entry_text} · for {useLive ? live.for_date : info.for_date}
        </div>
        <div style={{ marginTop: 4 }}>
          Entry price: <b>{num(price)}</b>{' '}
          {useLive ? (
            <span className="up">(live)</span>
          ) : (
            <span className="muted">
              (last close{info.assumes_no_gap ? '; assumes no opening gap, recompute at the open' : ''})
            </span>
          )}
          {' · '}Model: {modelLabel(info.model_used)} (inputs: {features.map(featureLabel).join(', ')}) · data to {fmtDate(info.as_of)}
          {latest.generated ? ` · model run ${fmtDate(latest.generated)}` : ''}
        </div>
        {(latest.missing_inputs || []).length > 0 && (
          <div className="amber" style={{ marginTop: 4 }}>
            Missing inputs: {latest.missing_inputs.join(', ')}. Run scripts\fetch_macro.py for the full model.
          </div>
        )}
        <div className="muted" style={{ marginTop: 6 }}>
          These are frequencies from similar past days, not certainties or trade signals. Both sides are calculated the
          same way.
        </div>
      </Panel>

      <div className="odds-grid">
        <Panel
          title="Probability of reaching each strike"
          actions={
            <span className="muted tiny">
              Touch = traded there at any time before the close. Close beyond = finished past it.
            </span>
          }
          bodyClass="flush"
        >
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th className="num">Distance</th>
                  <th className="num">Call strike</th>
                  <th className="num">Touch above</th>
                  <th className="num">Close above</th>
                  <th className="num">Put strike</th>
                  <th className="num">Touch below</th>
                  <th className="num">Close below</th>
                </tr>
              </thead>
              <tbody>
                {(rows || []).map((r, i) => (
                  <tr key={i}>
                    <td className="num">{r.distance_pct}%</td>
                    <td className="num">{r.call_strike}</td>
                    <td className="num">{oddsPct(r.p_touch_up)}</td>
                    <td className="num">{oddsPct(r.p_close_above)}</td>
                    <td className="num">{r.put_strike}</td>
                    <td className="num">{oddsPct(r.p_touch_down)}</td>
                    <td className="num">{oddsPct(r.p_close_below)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel title="How trustworthy (out of sample)">
          {(info.skill || []).map((r, i) => {
            const helps = !extra.length
              ? 'were not available to test'
              : typeof r.full_minus_vix_improvement === 'number'
                ? r.full_minus_vix_improvement > 0 && r.p < 0.05
                  ? 'helped'
                  : 'did not help'
                : 'not tested';
            return (
              <div key={i} style={{ marginBottom: 6 }}>
                <b>{r.subset}</b> ({r.days} days): {(100 * (r.skill_vix_vs_none || 0)).toFixed(1)}% better than
                knowing nothing using volatility and the gap; {extraText} {helps}
                {typeof r.p === 'number' ? ` (p ${r.p.toFixed(3)})` : ''}.
              </div>
            );
          })}
          {cal.length > 0 && (
            <>
              <div className="caps amber" style={{ margin: '10px 0 4px' }}>When the model said... it happened</div>
              <table className="mini-table">
                <tbody>
                  {cal.map((r, i) => (
                    <tr key={i}>
                      <td>{oddsPct(r.predicted)}</td>
                      <td>
                        {oddsPct(r.observed)} <span className="muted">({r.count.toLocaleString()} cases)</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </Panel>
      </div>
    </>
  );
}
