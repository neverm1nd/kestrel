import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Panel, Btn, Select } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

// Analysis only: nothing on this tab places an order.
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

export default function ExpiryTools() {
  // The expiry read fills the payoff spot, as in the old dashboard. Until then, the live NIFTY spot does.
  const [spot, setSpot] = useState('');
  useEffect(() => {
    api('/api/live/snapshot')
      .then((d) => setSpot((cur) => (cur === '' && d?.nifty_spot > 0 ? String(Math.round(d.nifty_spot)) : cur)))
      .catch(() => {});
  }, []);
  return (
    <div className="pro-grid">
      <ExpiryRead onSpot={setSpot} />
      <Payoff spot={spot} setSpot={setSpot} />
      <Greeks />
    </div>
  );
}

function ExpiryRead({ onSpot }) {
  const { kite } = useStore();
  const [under, setUnder] = useState('NIFTY');
  const [out, setOut] = useState(null); // { text } | { d }

  async function read() {
    if (!kite.authenticated) {
      setOut({ text: 'Connect to Kite first.' });
      return;
    }
    setOut({ text: 'Reading chain…' });
    try {
      const d = await api('/api/pro/expiry-read?underlying=' + under);
      // Max pain comes from the stored NIFTY reading every other screen uses, not the fresh chain.
      const ctx = under === 'NIFTY' ? await api('/api/market/option-context?underlying=NIFTY').catch(() => null) : null;
      if (d.error) {
        setOut({ text: d.error });
        return;
      }
      onSpot(String(d.spot));
      setOut({ d, sharedMaxPain: ctx?.live?.max_pain ?? null, sharedAsOf: ctx?.live?.ts ?? null });
    } catch (e) {
      setOut({ text: 'Failed: ' + e.message });
    }
  }

  return (
    <Panel title="Expiry read">
      <div className="inline-row">
        <Select value={under} onChange={setUnder} options={[
          ['NIFTY', 'NIFTY'], ['BANKNIFTY', 'BANKNIFTY'], ['SENSEX', 'SENSEX'],
        ]} />
        <Btn onClick={read}>Read</Btn>
      </div>
      <div className="mono-body">
        {out?.text && <div className="muted">{out.text}</div>}
        {out?.d && <ExpiryView d={out.d} sharedMaxPain={out.sharedMaxPain} sharedAsOf={out.sharedAsOf} />}
      </div>
    </Panel>
  );
}

function ExpiryView({ d, sharedMaxPain, sharedAsOf }) {
  const em = d.expected_move;
  const readTone = d.read === 'RANGE-LEANING' ? 'green-text' : d.read === 'TREND-RISK' ? 'red-text' : 'amber';
  return (
    <>
      <Row k="Expiry">{`${fmtDate(d.expiry)} · ${d.days_left} day(s) left · as of ${fmtDate(d.as_of)}`}</Row>
      <Row k="Spot">{xnum(d.spot)}</Row>
      <Row k="Expected move (ATM straddle)">
        {em.straddle
          ? `${xnum(em.straddle)} pts (${em.pct}%) → ${xnum(em.lower)} to ${xnum(em.upper)}`
          : '—'}
      </Row>
      <Row k="Call wall / put wall">{`${xnum(d.call_wall)} / ${xnum(d.put_wall)}`}</Row>
      <Row k="Max pain / PCR">
        {sharedMaxPain != null
          ? `${xnum(sharedMaxPain)} (stored reading ${sharedAsOf ? sharedAsOf.slice(11, 16) : '--'}) / ${xnum(d.pcr)}`
          : `${xnum(d.max_pain)} (fresh chain) / ${xnum(d.pcr)}`}
      </Row>
      <div style={{ margin: '8px 0' }}>
        <span className={`${readTone} strong`}>{d.read}</span> — {d.structure_family}
      </div>
      <div className="muted">Checks {d.checks_passed}/{d.checks_applicable}</div>
      {d.checks.map((c, i) => (
        <div key={i} className={c.passed === null ? 'dim' : c.passed ? 'green-text' : 'red-text'}>
          {c.passed === null ? '–' : c.passed ? '✓' : '✗'} {c.name}
        </div>
      ))}
      <div className="dim" style={{ marginTop: 8 }}>{d.note}</div>
    </>
  );
}

const blankLeg = () => ({ side: 'SELL', type: 'CE', strike: '', premium: '', lots: '1' });

function Payoff({ spot, setSpot }) {
  const [lot, setLot] = useState('75'); // NIFTY lot size, as in Trade → Proposals
  // NIFTY strikes are 50 points apart. New legs default to the strike nearest the spot.
  const atm = Number(spot) > 0 ? Math.round(Number(spot) / 50) * 50 : null;
  const [legs, setLegs] = useState([{ side: 'SELL', type: 'CE', strike: '', premium: '100', lots: '1' }]);
  useEffect(() => {
    if (atm) setLegs((ls) => ls.map((l) => (l.strike === '' ? { ...l, strike: String(atm) } : l)));
  }, [atm]);
  const [out, setOut] = useState(null);

  const setLeg = (i, key, value) => setLegs((ls) => ls.map((l, j) => (j === i ? { ...l, [key]: value } : l)));
  const removeLeg = (i) => setLegs((ls) => ls.filter((_, j) => j !== i));
  const addLeg = () => setLegs((ls) => [...ls, { ...blankLeg(), strike: atm ? String(atm) : '' }]);

  async function compute() {
    const parsed = [];
    for (const [i, l] of legs.entries()) {
      const strike = Number(l.strike);
      const premium = Number(l.premium);
      const lots = Number(l.lots);
      if (!(strike > 0) || !(premium >= 0) || !(lots >= 1)) {
        setOut({ text: `Leg ${i + 1}: enter a strike, a premium of 0 or more, and at least 1 lot.` });
        return;
      }
      parsed.push({ strike, type: l.type, side: l.side, premium, lots });
    }
    if (!parsed.length) {
      setOut({ text: 'Add at least one leg.' });
      return;
    }
    const s = Number(spot);
    if (!s) {
      setOut({ text: 'Enter a spot level (or run the expiry read first).' });
      return;
    }
    try {
      const d = await api('/api/pro/payoff', {
        method: 'POST',
        body: { legs: parsed, lot_size: Number(lot) || 75, spot_mid: s },
      });
      if (d.error) setOut({ text: d.error });
      else setOut({ d });
    } catch (e) {
      setOut({ text: e.message });
    }
  }

  return (
    <Panel title="Payoff at expiry">
      <div className="inline-row wrap">
        <label className="field-inline">
          Spot <input type="number" className="input small-input" value={spot} onChange={(e) => setSpot(e.target.value)} />
        </label>
        <label className="field-inline">
          Lot size <input type="number" className="input small-input" value={lot} onChange={(e) => setLot(e.target.value)} />
        </label>
      </div>
      <div className="table-wrap" style={{ overflowX: 'auto' }}>
      <table className="data-table" style={{ minWidth: 520 }}>
        <thead>
          <tr>
            <th>Side</th>
            <th>Type</th>
            <th className="num">Strike</th>
            <th className="num">Premium</th>
            <th className="num">Lots</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {legs.map((l, i) => (
            <tr key={i}>
              <td>
                <select className="input small-input" value={l.side} onChange={(e) => setLeg(i, 'side', e.target.value)}>
                  <option value="BUY">Buy</option>
                  <option value="SELL">Sell</option>
                </select>
              </td>
              <td>
                <select className="input small-input" value={l.type} onChange={(e) => setLeg(i, 'type', e.target.value)}>
                  <option value="CE">CE</option>
                  <option value="PE">PE</option>
                </select>
              </td>
              <td className="num">
                <input type="number" className="input small-input" style={{ width: 96 }} value={l.strike} onChange={(e) => setLeg(i, 'strike', e.target.value)} />
              </td>
              <td className="num">
                <input type="number" step="0.05" className="input small-input" style={{ width: 88 }} value={l.premium} onChange={(e) => setLeg(i, 'premium', e.target.value)} />
              </td>
              <td className="num">
                <input type="number" min="1" className="input small-input" style={{ width: 72 }} value={l.lots} onChange={(e) => setLeg(i, 'lots', e.target.value)} />
              </td>
              <td>
                <Btn small onClick={() => removeLeg(i)} disabled={legs.length === 1}>Remove</Btn>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      <div className="inline-row">
        <Btn small onClick={addLeg}>Add leg</Btn>
        <Btn onClick={compute}>Compute</Btn>
      </div>
      <div className="mono-body">
        {out?.text && <div className="red-text">{out.text}</div>}
        {out?.d && <PayoffView d={out.d} />}
      </div>
    </Panel>
  );
}

function PayoffView({ d }) {
  return (
    <>
      <Row k="Net premium">{'₹ ' + xnum(d.net_premium_inr)}</Row>
      <Row k="Max / min in range">{`₹ ${xnum(d.max_in_range)} / ₹ ${xnum(d.min_in_range)}`}</Row>
      <Row k="Breakevens (approx)">
        {d.breakevens_approx.length ? d.breakevens_approx.join(', ') : 'none in range'}
      </Row>
      <table className="data-table" style={{ marginTop: 6 }}>
        <tbody>
          {d.grid.map((g, i) => (
            <tr key={i}>
              <td>{xnum(g.spot)}</td>
              <td className={`num ${g.pnl >= 0 ? 'green-text' : 'red-text'}`}>{xnum(g.pnl)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="dim" style={{ marginTop: 6 }}>{d.note}</div>
    </>
  );
}

function Greeks() {
  const { kite } = useStore();
  const [out, setOut] = useState(null);

  async function load() {
    if (!kite.authenticated) {
      setOut({ text: 'Connect to Kite first.' });
      return;
    }
    try {
      setOut({ d: await api('/api/pro/greeks') });
    } catch (e) {
      setOut({ text: 'Failed: ' + e.message });
    }
  }

  useEffect(() => {
    load();
  }, [kite.authenticated]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <Panel title="Portfolio Greeks" actions={<Btn small onClick={load}>Refresh</Btn>}>
      <div className="mono-body">
        {out?.text && <div className="muted">{out.text}</div>}
        {out?.d && <GreeksView d={out.d} />}
      </div>
    </Panel>
  );
}

function GreeksView({ d }) {
  const t = d.total;
  return (
    <>
      <Row k="Net delta (units)">{xnum(t.delta)}</Row>
      <Row k="Net gamma">{xnum(t.gamma)}</Row>
      <Row k="Theta per day">{'₹ ' + xnum(t.theta)}</Row>
      <Row k="Vega per 1% IV">{'₹ ' + xnum(t.vega)}</Row>
      <div style={{ marginTop: 6 }}>
        {d.positions.length ? (
          d.positions.map((p, i) =>
            p.note ? (
              <div key={i} className="dim">{p.tradingsymbol}: {p.note}</div>
            ) : (
              <div key={i}>
                {p.tradingsymbol} qty {p.qty} · Δ {xnum(p.delta)} · θ ₹{xnum(p.theta_per_day)}/day · IV {p.iv}%
              </div>
            )
          )
        ) : (
          <div className="dim">No open option positions.</div>
        )}
      </div>
      <div className="dim" style={{ marginTop: 6 }}>{d.delta_note}</div>
    </>
  );
}
