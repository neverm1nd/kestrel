import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Panel, Metric, Empty, toneOf } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

const PERIODS = [
  ['day', 'Day on day', 'day_on_day', 'vs prev day'],
  ['week', 'Week on week', 'week_on_week', 'vs prev week'],
  ['month', 'Month on month', 'month_on_month', 'vs prev month'],
];

// Crore amounts, signed. Null shows an em dash.
const fmtCr = (n) =>
  n === null || n === undefined
    ? '—'
    : (n > 0 ? '+' : '') + Number(n).toLocaleString('en-IN', { maximumFractionDigits: 0 }) + ' cr';
const fmtSigned = (n, unit = '') =>
  n === null || n === undefined
    ? '—'
    : (n > 0 ? '+' : '') + Number(n).toLocaleString('en-IN', { maximumFractionDigits: 0 }) + unit;
const fmtN = (n) =>
  n === null || n === undefined ? '—' : Number(n).toLocaleString('en-IN');

export default function FiiDii() {
  const { syncVersion } = useStore();
  const [board, setBoard] = useState(null);
  const [error, setError] = useState('');
  const [period, setPeriod] = useState('day');

  useEffect(() => {
    api('/api/fii-dii')
      .then((d) => {
        setBoard(d);
        setError('');
      })
      .catch((e) => setError(e.message));
  }, [syncVersion]);

  if (error && !board) {
    return <Panel><div className="muted">Could not load FII/DII data: {error}</div></Panel>;
  }
  if (!board) {
    return <Panel><div className="muted">Loading...</div></Panel>;
  }

  return (
    <div className="stack">
      <div className="toolbar">
        <span className="amber caps">FII / DII Flows</span>
        <span className="dim">₹ crore · cash market + F&amp;O positions</span>
      </div>
      <div className="muted tiny">
        As of {fmtDate(board.as_of)} · next auto-fetch {fmtDate(board.next_autofetch)}
      </div>
      <FlowsBody board={board} period={period} setPeriod={setPeriod} />
    </div>
  );
}

function FlowsBody({ board, period, setPeriod }) {
  const a = board.analytics;
  if (!a.days) {
    return (
      <Panel>
        <div className="muted">No FII/DII data yet. Click Sync all to fetch it from NSE.</div>
      </Panel>
    );
  }
  const w = a.windows;
  const L = a.latest;
  const f = board.fo;
  const n = board.narrative;
  const tone = toneOf;

  const cards = [
    ['FII today', fmtCr(L.fii_net), L.date, tone(L.fii_net)],
    ['DII today', fmtCr(L.dii_net), L.date, tone(L.dii_net)],
    ['FII 5 days', fmtCr(w['5d'].fii_net), `avg ${fmtCr(w['5d'].fii_avg)}/day`, tone(w['5d'].fii_net)],
    ['DII 5 days', fmtCr(w['5d'].dii_net), `avg ${fmtCr(w['5d'].dii_avg)}/day`, tone(w['5d'].dii_net)],
    ['FII 20 days', fmtCr(w['20d'].fii_net), `avg ${fmtCr(w['20d'].fii_avg)}/day`, tone(w['20d'].fii_net)],
    ['DII 20 days', fmtCr(w['20d'].dii_net), `avg ${fmtCr(w['20d'].dii_avg)}/day`, tone(w['20d'].dii_net)],
    [
      'FII index futures',
      f.days ? fmtSigned(f.fut_net) : '—',
      f.days ? `${f.fut_bias} · ${fmtDate(f.latest_date)}` : 'no F&O data yet',
      f.days ? tone(f.fut_net) : 'neutral',
    ],
  ];

  const fo = f.days
    ? [
        ['FII index futures net', fmtSigned(f.fut_net, ' contracts'), f.fut_net],
        ['Change vs previous', fmtSigned(f.fut_change_1d, ' contracts'), f.fut_change_1d],
        ['5-session average', fmtSigned(f.fut_avg_5d, ' contracts'), f.fut_avg_5d],
        ['FII index calls net', fmtSigned(f.call_net, ' contracts'), f.call_net],
        ['FII index puts net', fmtSigned(f.put_net, ' contracts'), f.put_net],
      ]
    : null;

  const recs = board.records.slice(-20);
  const maxAbs = Math.max(1, ...recs.flatMap((r) => [Math.abs(r.fii_net), Math.abs(r.dii_net)]));
  const barPct = (v) => (Math.abs(v) / maxAbs) * 50;
  const rowsSorted = [...board.records].reverse();
  const periodDef = PERIODS.find((p) => p[0] === period);
  const periodRows = [...board[periodDef[2]]].reverse();

  return (
    <>
      <div className="fii-cards">
        {cards.map(([label, val, sub, t]) => (
          <div className="tile" key={label}>
            <div className="tile-label">{label}</div>
            <div className={`tile-value ${t}`}>{val}</div>
            <div className="tile-sub">{sub}</div>
          </div>
        ))}
      </div>

      <Panel title="What the flows say">
        {n.sentences.map((s, i) => (
          <p key={i} className="prose">{s}</p>
        ))}
      </Panel>

      <Panel title="Trend (5-day vs 20-day average)">
        <div className="tile-grid">
          <div>
            <span className="muted">FII:</span> <b>{a.trend.fii}</b>
            <div className="dim tiny">
              {a.streak.fii.days} session(s) of {a.streak.fii.direction} in a row · strength {n.strength.fii}
            </div>
          </div>
          <div>
            <span className="muted">DII:</span> <b>{a.trend.dii}</b>
            <div className="dim tiny">
              {a.streak.dii.days} session(s) of {a.streak.dii.direction} in a row · strength {n.strength.dii}
            </div>
          </div>
          <div>
            <span className="muted">5-day combined:</span>{' '}
            <b className={tone(a.combined_5d)}>{fmtCr(a.combined_5d)}</b>
            <div className="dim tiny">
              {a.absorption_pct !== null ? a.absorption_pct + '% of the opposite flow absorbed' : 'no offset between FII and DII'}
            </div>
          </div>
        </div>
      </Panel>

      <Panel title={`FII F&O positioning${f.days ? ' · ' + fmtDate(f.latest_date) : ''}`}>
        {fo ? (
          <>
            <div className="tile-grid">
              {fo.map(([label, val, raw]) => (
                <div key={label}>
                  <div className="tile-label">{label}</div>
                  <b className={tone(raw)}>{val}</b>
                </div>
              ))}
            </div>
            <div className="dim tiny" style={{ marginTop: 8 }}>
              Index futures net long (positive) means foreign money is betting on the index rising. Index options show
              where that money is hedging or speculating. Read it alongside the cash flows above.
            </div>
          </>
        ) : (
          <div className="muted">No F&amp;O positioning data yet. Sync all fetches it.</div>
        )}
      </Panel>

      <Panel title={`Daily net flows, last ${recs.length} sessions`}>
        <div className="legend">
          <span className="swatch cyan" /> FII <span className="swatch amber" /> DII · left = sell, right = buy
        </div>
        {recs.map((r) => (
          <div key={r.date}>
            <div className="flow-row">
              <span className="muted">{fmtDate(r.date)}</span>
              <Track v={r.fii_net} pct={barPct(r.fii_net)} color="var(--cyan)" />
              <span className={`right ${tone(r.fii_net)}`}>FII {fmtCr(r.fii_net)}</span>
            </div>
            <div className="flow-row bottom">
              <span />
              <Track v={r.dii_net} pct={barPct(r.dii_net)} color="var(--amber)" />
              <span className={`right ${tone(r.dii_net)}`}>DII {fmtCr(r.dii_net)}</span>
            </div>
          </div>
        ))}
      </Panel>

      <Panel
        title="Day on day, week on week, month on month"
        actions={PERIODS.map(([k, label]) => (
          <button key={k} type="button" className={`chip ${period === k ? 'on' : ''}`} onClick={() => setPeriod(k)}>
            {label}
          </button>
        ))}
      >
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Period</th>
                <th className="num">FII net</th>
                <th className="num">FII {periodDef[3]}</th>
                <th className="num">DII net</th>
                <th className="num">DII {periodDef[3]}</th>
                <th className="num">Combined</th>
                <th className="num">FII avg/day</th>
                <th className="num">DII avg/day</th>
              </tr>
            </thead>
            <tbody>
              {periodRows.length === 0 ? (
                <tr><td colSpan={8} className="muted">No data for this view yet.</td></tr>
              ) : (
                periodRows.map((r) => (
                  <tr key={r.key}>
                    <td>
                      {r.key}
                      {r.days > 1 && <span className="dim"> ({r.days}d)</span>}
                    </td>
                    <td className={`num ${tone(r.fii_net)}`}>{fmtCr(r.fii_net)}</td>
                    <td className={`num ${tone(r.fii_change)}`}>{fmtCr(r.fii_change)}</td>
                    <td className={`num ${tone(r.dii_net)}`}>{fmtCr(r.dii_net)}</td>
                    <td className={`num ${tone(r.dii_change)}`}>{fmtCr(r.dii_change)}</td>
                    <td className={`num ${tone(r.combined)}`}>{fmtCr(r.combined)}</td>
                    <td className="num muted">{fmtCr(r.fii_avg)}</td>
                    <td className="num muted">{fmtCr(r.dii_avg)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel title="Raw cash data">
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Date</th>
                <th className="num">FII Buy</th>
                <th className="num">FII Sell</th>
                <th className="num">FII Net</th>
                <th className="num">DII Buy</th>
                <th className="num">DII Sell</th>
                <th className="num">DII Net</th>
                <th className="num">Combined</th>
              </tr>
            </thead>
            <tbody>
              {rowsSorted.map((r) => {
                const comb = r.fii_net + r.dii_net;
                return (
                  <tr key={r.date}>
                    <td>{fmtDate(r.date)}</td>
                    <td className="num muted">{fmtN(r.fii_buy)}</td>
                    <td className="num muted">{fmtN(r.fii_sell)}</td>
                    <td className={`num ${tone(r.fii_net)}`}>{fmtCr(r.fii_net)}</td>
                    <td className="num muted">{fmtN(r.dii_buy)}</td>
                    <td className="num muted">{fmtN(r.dii_sell)}</td>
                    <td className={`num ${tone(r.dii_net)}`}>{fmtCr(r.dii_net)}</td>
                    <td className={`num ${tone(comb)}`}>{fmtCr(comb)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  );
}

function Track({ v, pct, color }) {
  const left = v < 0 ? 50 - pct : 50;
  return (
    <div className="track">
      <div className="track-mid" />
      <div className="track-bar" style={{ left: `${left}%`, width: `${pct}%`, background: color }} />
    </div>
  );
}
