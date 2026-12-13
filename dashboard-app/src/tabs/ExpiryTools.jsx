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
  // The expiry read fills the payoff spot, as in the old dashboard.
  const [spot, setSpot] = useState('');
  return (
    <div className="pro-grid">
      <ExpiryRead onSpot={setSpot} />
      <Payoff spot={spot} setSpot={setSpot} />
      <Greeks />
      <TelegramLog />
      <JournalStats />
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
      if (d.error) {
        setOut({ text: d.error });
        return;
      }
      onSpot(String(d.spot));
      setOut({ d });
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
        {out?.d && <ExpiryView d={out.d} />}
      </div>
    </Panel>
  );
}

function ExpiryView({ d }) {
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
      <Row k="Max pain / PCR">{`${xnum(d.max_pain)} / ${xnum(d.pcr)}`}</Row>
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

function Payoff({ spot, setSpot }) {
  const [lot, setLot] = useState('25');
  const [legs, setLegs] = useState(
    '[{"strike": 23000, "type": "CE", "side": "SELL", "premium": 100, "lots": 1}]'
  );
  const [out, setOut] = useState(null);

  async function compute() {
    let parsed;
    try {
      parsed = JSON.parse(legs);
    } catch {
      setOut({ text: 'Legs must be valid JSON.' });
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
        body: { legs: parsed, lot_size: Number(lot) || 25, spot_mid: s },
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
      <textarea className="textarea" rows={4} value={legs} onChange={(e) => setLegs(e.target.value)} />
      <div className="inline-row">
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

function TelegramLog() {
  const [status, setStatus] = useState('');
  const [entries, setEntries] = useState(null);
  const [error, setError] = useState('');

  async function load() {
    try {
      const d = await api('/api/telegram/log?limit=150');
      setStatus(
        !d.configured
          ? '· not configured (add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to .env)'
          : d.running
            ? '· connected'
            : '· configured but not running (restart the server)'
      );
      setEntries(d.entries || []);
      setError('');
    } catch (e) {
      setError('Failed: ' + e.message);
    }
  }

  useEffect(() => {
    load();
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, []);

  return (
    <Panel
      title={<>Telegram log <span className="dim">{status}</span></>}
      actions={<Btn small onClick={load}>Refresh</Btn>}
      className="span-full"
    >
      <div className="scroll-box tall">
        {error && <div className="red-text">{error}</div>}
        {!entries ? null : entries.length === 0 ? (
          <div className="muted">No Telegram traffic yet. Send /test to the bot.</div>
        ) : (
          entries.map((e, i) => {
            const mine = e.dir === 'out';
            const failed = e.result && e.result.startsWith('failed');
            const tone = failed ? 'red-text' : mine ? 'cyan' : 'green-text';
            return (
              <div key={i} className="tg-entry">
                <span className="dim">{(e.at || '').replace('T', ' ')}</span>
                <span className={`${tone} tg-arrow`}>{mine ? '→ bot' : '← you'}</span>
                <span className="muted">[{e.kind}]</span>
                <div className="tg-text">{e.text}</div>
                {e.result && <div className={`${tone} tiny tg-text`}>{e.result}</div>}
              </div>
            );
          })
        )}
      </div>
    </Panel>
  );
}

function JournalStats() {
  const [d, setD] = useState(null);
  const [error, setError] = useState('');

  async function load() {
    try {
      setD(await api('/api/pro/journal'));
      setError('');
    } catch (e) {
      setError('Failed: ' + e.message);
    }
  }

  useEffect(() => {
    load();
  }, []);

  const block = (title, obj) => (
    <>
      <div className="muted" style={{ marginTop: 6 }}>{title}</div>
      {Object.entries(obj || {}).map(([k, v]) => (
        <div key={k}>
          {k}: {v.trades} trades · net ₹{xnum(v.net)} · avg ₹{xnum(v.avg)}
        </div>
      ))}
    </>
  );

  return (
    <Panel title="Journal statistics" actions={<Btn small onClick={load}>Refresh</Btn>}>
      <div className="mono-body">
        {error && <div className="red-text">{error}</div>}
        {d && !d.trades && <div className="muted">{d.note}</div>}
        {d && d.trades ? (
          <>
            <Row k="Closed trades">{d.trades}</Row>
            <Row k="Net P&L">{'₹ ' + xnum(d.net)}</Row>
            <Row k="Win rate">{d.win_rate + '%'}</Row>
            <Row k="Avg win / avg loss">{`₹ ${xnum(d.avg_win)} / ₹ ${xnum(d.avg_loss)}`}</Row>
            <Row k="Expectancy per trade">{'₹ ' + xnum(d.expectancy)}</Row>
            {d.followed_plan_pct !== null && <Row k="Followed plan">{d.followed_plan_pct + '%'}</Row>}
            {block('By strategy', d.by_strategy)}
            {block('By weekday', d.by_weekday)}
          </>
        ) : null}
      </div>
    </Panel>
  );
}
