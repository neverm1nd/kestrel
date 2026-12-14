import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Btn, Empty, Select } from '../components/ui.jsx';
import { useLiveTicks, LiveBadge } from '../live.jsx';
import { fmtDate } from '../dates.js';
import { grouped, signed } from '../numfmt.js';
import { spotVsMaxPain } from '../levels.js';

const UNDERLYINGS = [
  ['NIFTY', 'NIFTY 50'],
  ['SENSEX', 'SENSEX'],
  ['BANKNIFTY', 'NIFTY BANK'],
];
const REFRESH_MS = 30000;

const fmtN = (n) => (n === null || n === undefined ? '—' : Number(n).toLocaleString('en-IN'));
const fmtPct = (n, plus = true) =>
  n === null || n === undefined ? '—' : (plus && n > 0 ? '+' : '') + n + '%';
// Strike guidance by days to expiry. Information only: the trade engine still picks its own strikes.
const dteGuide = (d) =>
  d === null || d === undefined
    ? ''
    : d <= 1
      ? `${d}-DTE guide: wider wings, lower delta (about 5 to 10), gamma and theta move fast`
      : d <= 3
        ? `${d}-DTE guide: moderate wings, delta about 10 to 15`
        : `${d}-DTE guide: standard wings, delta about 15 to 20`;
const changeTone = (v) => (v === null || v === undefined ? 'dim' : v >= 0 ? 'up' : 'down');

export default function OptionChain() {
  const { kite } = useStore();
  const [tick, setTick] = useState(0); // bumps on Refresh
  const [under, setUnder] = useState('NIFTY');
  const [expiries, setExpiries] = useState(null); // groups from /api/expiries
  const [expiry, setExpiry] = useState('');
  const [chain, setChain] = useState(null);
  // NIFTY max pain (stored chain reading) and live spot: the same numbers Dashboard shows.
  const [levels, setLevels] = useState(null);
  useEffect(() => {
    let alive = true;
    const pull = () =>
      Promise.all([
        api('/api/market/option-context?underlying=NIFTY').catch(() => null),
        api('/api/live/snapshot').catch(() => null),
      ]).then(([ctx, snap]) => {
        if (!alive) return;
        const live = ctx?.live || null;
        setLevels({
          maxPain: typeof live?.max_pain === 'number' ? live.max_pain : null,
          spot: typeof snap?.nifty_spot === 'number' && snap.nifty_spot > 0 ? snap.nifty_spot : null,
        });
      });
    pull();
    const id = setInterval(pull, 30000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, []);
  const [status, setStatus] = useState('');
  const [head, setHead] = useState('Pick an underlying and expiry.');
  const ticks = useLiveTicks(
    'chain',
    chain ? chain.rows.flatMap((r) => [r.call?.token, r.put?.token]) : []
  );

  // Expiry calendar, for the dropdown.
  useEffect(() => {
    if (!kite.authenticated) return;
    api('/api/expiries?months=3')
      .then((d) => setExpiries(d.groups || []))
      .catch(() => {});
  }, [kite.authenticated]);

  // Expiries that have option contracts for the chosen index.
  const dates = (expiries || []).filter((g) => g.index_contracts.some((c) => c.name === under && c.options > 0));

  // Keep the chosen expiry valid when the index changes.
  useEffect(() => {
    if (!dates.length) {
      setExpiry('');
      setChain(null);
      setHead(expiries ? 'No option expiries for ' + under + ' in the next 3 months.' : 'Pick an underlying and expiry.');
      return;
    }
    if (!dates.some((g) => g.expiry === expiry)) setExpiry(dates[0].expiry);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [under, expiries]);

  // Load the chain for the chosen index and expiry, and refresh it.
  useEffect(() => {
    if (!kite.authenticated || !expiry) return undefined;
    let cancelled = false;
    async function load() {
      setStatus('Loading...');
      try {
        const d = await api(`/api/option-chain?underlying=${under}&expiry=${expiry}&window=12`);
        if (cancelled) return;
        setStatus('Updated ' + d.as_of);
        if (d.error) {
          setHead(d.error);
          setChain(null);
        } else {
          setChain(d);
        }
      } catch (e) {
        if (cancelled) return;
        setStatus('Failed');
        setHead('Error: ' + e.message);
      }
    }
    load();
    const id = setInterval(load, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [kite.authenticated, under, expiry, tick]);

  if (!kite.authenticated) {
    return <Empty>Connect to Kite to load the option chain.</Empty>;
  }

  return (
    <div className="stack">
      <div className="toolbar wrap">
        <Select value={under} onChange={setUnder} options={UNDERLYINGS} className="input small-input" />
        <Select
          value={expiry}
          onChange={setExpiry}
          options={dates.map((g) => [g.expiry, `${fmtDate(g.expiry)} (${g.weekday}, ${g.days_left}d)`])}
          className="input date-select"
        />
        <Btn tone="amber" small onClick={() => setTick((t) => t + 1)}>Refresh</Btn>
        <span className="grow" />
        <LiveBadge />
        <span className="muted">{status}</span>
      </div>

      <div className="panel head-line">
        {chain ? (
          <>
            <span className="amber caps">{chain.underlying}</span>
            <span className="spot">{fmtN(chain.spot)}</span>
            <span>
              Expiry {fmtDate(chain.expiry)} · {chain.days_left} day{chain.days_left === 1 ? '' : 's'} left · ATM {fmtN(chain.atm)}
            </span>
            <span className="muted tiny">{dteGuide(chain.days_left)}</span>
          </>
        ) : (
          head
        )}
      </div>

      {chain && <ChainTable d={chain} ticks={ticks} maxPain={chain.underlying === 'NIFTY' && levels?.maxPain != null ? levels.maxPain : chain.max_pain} />}
      {chain && <ChainFooter d={chain} levels={levels} />}
    </div>
  );
}

// Live ticks override REST values only where they carry a number. Quote-mode ticks have no OI.
function withLive(leg, tick) {
  if (!leg) return null;
  const out = { ...leg };
  for (const [k, v] of Object.entries(tick || {})) {
    if (v !== null && v !== undefined) out[k] = v;
  }
  return out;
}

// '—' means the strike has no contract on this side. 'n/a' means the contract exists but its IV can't be solved
// (deep in the money: the price is almost all intrinsic value).
function ivCell(leg) {
  if (!leg) return '—';
  if (leg.iv) return `${leg.iv}%`;
  return <span title="Deep in the money: IV can't be solved from this price">n/a</span>;
}

function ChainTable({ d, ticks, maxPain }) {
  return (
    <div className="table-wrap">
      <table className="chain-table">
        <thead>
          <tr className="group-head">
            <th colSpan={4} className="up">CALLS</th>
            <th>STRIKE</th>
            <th colSpan={4} className="down">PUTS</th>
          </tr>
          <tr className="sub-head">
            <th className="num">OI</th>
            <th className="num">OI Δ%</th>
            <th className="num">LTP</th>
            <th className="num">IV</th>
            <th className="center">Strike</th>
            <th className="num">IV</th>
            <th className="num">LTP</th>
            <th className="num">OI Δ%</th>
            <th className="num">OI</th>
          </tr>
        </thead>
        <tbody>
          {d.rows.map((r) => {
            const c = withLive(r.call, ticks[r.call?.token]);
            const p = withLive(r.put, ticks[r.put?.token]);
            const cw = c ? ((c.oi / d.max_call_oi) * 100).toFixed(1) : 0;
            const pw = p ? ((p.oi / d.max_put_oi) * 100).toFixed(1) : 0;
            const cd = c && c.oi_change_pct !== null ? c.oi_change_pct : null;
            const pd = p && p.oi_change_pct !== null ? p.oi_change_pct : null;
            return (
              <tr key={r.strike} className={r.is_atm ? 'atm' : ''}>
                <td className="num oi-call">
                  <div className="oi-bar call" style={{ width: `${cw}%` }} />
                  <span>{c ? fmtN(c.oi) : '—'}</span>
                </td>
                <td className={`num ${changeTone(cd)}`}>{fmtPct(cd)}</td>
                <td className="num strong">{c ? grouped(c.ltp, 2) : '—'}</td>
                <td className="num muted">{ivCell(c)}</td>
                <td className="center strong nowrap">
                  {fmtN(r.strike)}
                  {r.strike === maxPain && (
                    <span className="purple" title="Max pain: the strike where option sellers lose the least at expiry">
                      {' '}◆
                    </span>
                  )}
                </td>
                <td className="num muted">{ivCell(p)}</td>
                <td className="num strong">{p ? grouped(p.ltp, 2) : '—'}</td>
                <td className={`num ${changeTone(pd)}`}>{fmtPct(pd)}</td>
                <td className="num oi-put">
                  <div className="oi-bar put" style={{ width: `${pw}%` }} />
                  <span>{p ? fmtN(p.oi) : '—'}</span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="muted tiny" style={{ padding: '8px 4px' }}>
        <span className="purple">◆</span> max pain strike · n/a = IV can't be solved (deep in the money) · — = no contract at this strike
      </div>
    </div>
  );
}

function ChainFooter({ d, levels }) {
  // NIFTY uses the same stored max pain and live spot as Dashboard, so the percentage agrees there.
  const stored = d.underlying === 'NIFTY' && levels?.maxPain != null && levels?.spot != null;
  const mp = stored ? levels.maxPain : d.max_pain;
  const spot = stored ? levels.spot : d.spot;
  const mpPct = spotVsMaxPain(spot, mp);
  const sp = mpPct === null ? null : { points: spot - mp, pct: mpPct };
  const ivp = d.iv_percentile;
  const ivpText = ivp.percentile !== null ? ivp.percentile + '%' : `collecting ${ivp.samples}/${ivp.needed || 20} days`;
  const cells = [
    { label: 'PCR', value: d.pcr, sub: 'Put OI ÷ Call OI' },
    {
      label: 'Max Pain',
      value: fmtN(mp),
      sub: sp ? `Spot ${signed(sp.points, 0)} (${signed(sp.pct, 2, '%')})` : '',
      tone: sp ? (sp.points >= 0 ? 'up' : 'down') : '',
    },
    { label: 'ATM IV', value: d.atm_iv !== null ? d.atm_iv + '%' : '—', sub: 'annualised' },
    { label: 'IV Percentile', value: ivpText, sub: '1-year rank of ATM IV' },
  ];
  return (
    <div className="footer-grid">
      {cells.map((c) => (
        <div className="tile" key={c.label}>
          <div className="tile-label">{c.label}</div>
          <div className={`tile-value ${c.tone || ''}`}>{c.value ?? '—'}</div>
          <div className="tile-sub">{c.sub}</div>
        </div>
      ))}
    </div>
  );
}
