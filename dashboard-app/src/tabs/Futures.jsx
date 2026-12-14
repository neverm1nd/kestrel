import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel, Empty, toneOf } from '../components/ui.jsx';
import { useLiveTicks, LiveBadge } from '../live.jsx';
import { fmtDate } from '../dates.js';
import { fixed } from '../numfmt.js';

const REFRESH_MS = 10000;

const fmt = (n) =>
  n === null || n === undefined ? '—' : Number(n).toLocaleString('en-IN', { maximumFractionDigits: 2 });
const pct = (n) => (n === null || n === undefined ? '—' : (n > 0 ? '+' : '') + fixed(n, 2) + '%');
const signed = (n) => (n > 0 ? '+' : '') + n;
// Sign from the number, then format: '+1,234.50'.
const sgnFmt = (n) => (n > 0 ? '+' : '') + fmt(n);

// Rows grouped by region, with a header row when the region changes.
function regionRows(rows) {
  const out = [];
  let last = null;
  for (const r of rows) {
    if (r.region !== last) {
      out.push({ header: r.region });
      last = r.region;
    }
    out.push({ row: r });
  }
  return out;
}

export default function Futures() {
  const [asOf, setAsOf] = useState('');
  const [global, setGlobal] = useState(null);
  const [etf, setEtf] = useState(null);
  const [commodities, setCommodities] = useState(null);
  const [india, setIndia] = useState(null);

  const load = useCallback(async () => {
    const [g, e, c, f] = await Promise.allSettled([
      api('/api/market/global-futures'),
      api('/api/market/etf-proxies'),
      api('/api/market/commodities'),
      api('/api/market/futures'),
    ]);
    setGlobal(g.status === 'fulfilled' ? g.value : { rows: [], missing: [] });
    setEtf(e.status === 'fulfilled' ? e.value : { rows: [], missing: [] });
    setCommodities(c.status === 'fulfilled' ? c.value : { rows: [], missing: [] });
    setIndia(f.status === 'fulfilled' ? f.value : { available: false, reason: f.reason?.message, rows: [] });
    setAsOf('Updated ' + new Date().toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata' }) + ' IST');
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, REFRESH_MS);
    return () => clearInterval(id);
  }, [load]);

  const indiaRows = india?.rows || [];
  const ticks = useLiveTicks('fut', indiaRows.map((r) => r.token));
  const up = indiaRows.filter((r) => r.change_pct > 0).length;
  const down = indiaRows.filter((r) => r.change_pct < 0).length;
  const lean =
    indiaRows.length && up === indiaRows.length
      ? 'All index futures are up on the day.'
      : indiaRows.length && down === indiaRows.length
        ? 'All index futures are down on the day.'
        : 'Index futures are mixed on the day.';

  return (
    <div className="stack">
      <div className="toolbar">
        <span className="amber caps">Index Futures</span>
        <span className="dim">overseas futures trade while India is open · Indian futures live from Kite</span>
        <span className="grow" />
        <LiveBadge />
        <span className="muted">{asOf}</span>
      </div>

      <Panel title="Global index futures">
        {!global ? (
          <div className="muted">Loading...</div>
        ) : !global.rows?.length ? (
          <Empty>Overseas futures unavailable right now.</Empty>
        ) : (
          <>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Future</th>
                  <th className="num">Last</th>
                  <th className="num">Chg</th>
                  <th className="num">Chg %</th>
                </tr>
              </thead>
              <tbody>
                {regionRows(global.rows).map((g, i) =>
                  g.header ? (
                    <tr key={'h' + i}><td colSpan={4} className="region">{g.header}</td></tr>
                  ) : (
                    <tr key={g.row.name}>
                      <td>
                        {g.row.name} <span className="dim">{g.row.country}</span>
                      </td>
                      <td className="num">{Number(g.row.price).toLocaleString('en-IN')}</td>
                      <td className={`num ${toneOf(g.row.change_pct)}`}>{signed(g.row.change)}</td>
                      <td className={`num ${toneOf(g.row.change_pct)}`}>{pct(g.row.change_pct)}</td>
                    </tr>
                  )
                )}
              </tbody>
            </table>
            {global.missing?.length > 0 && <div className="dim tiny">No data from source: {global.missing.join(', ')}</div>}
          </>
        )}
      </Panel>

      <Panel title="US-listed ETF proxies · Europe & Asia · pre-market and after-hours">
        {!etf ? (
          <div className="muted">Loading...</div>
        ) : !etf.rows?.length ? (
          <Empty>ETF proxies unavailable right now.</Empty>
        ) : (
          <>
            <table className="data-table">
              <thead>
                <tr>
                  <th>ETF</th>
                  <th className="num">Last</th>
                  <th className="num">Chg</th>
                  <th className="num">Chg %</th>
                  <th className="num">As of</th>
                </tr>
              </thead>
              <tbody>
                {regionRows(etf.rows).map((g, i) =>
                  g.header ? (
                    <tr key={'h' + i}><td colSpan={5} className="region">{g.header}</td></tr>
                  ) : (
                    <tr key={g.row.name}>
                      <td>{g.row.name}</td>
                      <td className="num">{fmt(g.row.price)}</td>
                      <td className={`num ${toneOf(g.row.change_pct)}`}>{sgnFmt(g.row.change)}</td>
                      <td className={`num ${toneOf(g.row.change_pct)}`}>{pct(g.row.change_pct)}</td>
                      <td className="num dim">{fmtDate(g.row.as_of)}</td>
                    </tr>
                  )
                )}
              </tbody>
            </table>
            <div className="dim tiny note">
              These trade on US exchanges only: pre-market about 1:30 pm to 7 pm IST, after-hours about 1:30 am to 5:30
              am IST. They are closed through the early Indian morning, so for the 9:15 open rely on the last overseas
              close. The ETF moves are a proxy for the index, not the index itself.
              {etf.missing?.length ? ' · No data from source: ' + etf.missing.join(', ') : ''}
            </div>
          </>
        )}
      </Panel>

      <Panel title="Gold, oil & USD/INR · moves Indian sectors and the rupee">
        {!commodities ? (
          <div className="muted">Loading...</div>
        ) : !commodities.rows?.length ? (
          <Empty>Gold, oil and USD/INR unavailable right now.</Empty>
        ) : (
          <>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Market</th>
                  <th className="num">Last</th>
                  <th className="num">Chg</th>
                  <th className="num">Chg %</th>
                </tr>
              </thead>
              <tbody>
                {commodities.rows.map((r) => (
                  <tr key={r.name}>
                    <td>{r.name}</td>
                    <td className="num">{fmt(r.price)}</td>
                    <td className={`num ${toneOf(r.change_pct)}`}>{sgnFmt(r.change)}</td>
                    <td className={`num ${toneOf(r.change_pct)}`}>{pct(r.change_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="dim tiny note">
              Crude up = bigger import bill, higher inflation risk, pressure on oil marketing and aviation stocks. Rupee
              weakening (USD/INR up) = FII outflow risk. Gold is a safe-haven read.
              {commodities.missing?.length ? ' · No data from source: ' + commodities.missing.join(', ') : ''}
            </div>
          </>
        )}
      </Panel>

      <Panel title="India index futures · near month · Kite">
        {!india ? (
          <div className="muted">Loading...</div>
        ) : !india.available ? (
          <Empty>{india.reason || 'Index futures unavailable right now.'}</Empty>
        ) : (
          <>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Future</th>
                  <th className="num">Expiry</th>
                  <th className="num">Last</th>
                  <th className="num">Chg</th>
                  <th className="num">Chg %</th>
                  <th className="num">Spot %</th>
                  <th className="num">Basis</th>
                  <th className="num">OI chg %</th>
                  <th className="num">Volume</th>
                </tr>
              </thead>
              <tbody>
                {indiaRows.map((r) => {
                  const t = ticks[r.token];
                  const last = t?.ltp ?? r.last_price;
                  const chg = t && t.close ? t.ltp - t.close : r.change;
                  const chgPct = t && t.close ? (chg / t.close) * 100 : r.change_pct;
                  return (
                  <tr key={r.token}>
                    <td>
                      {r.name} <span className="dim">{r.exchange}</span>
                    </td>
                    <td className="num">
                      {fmtDate(r.expiry)} <span className="dim">{r.days_left}d</span>
                    </td>
                    <td className="num">{fmt(last)}</td>
                    <td className={`num ${toneOf(chg)}`}>{sgnFmt(chg)}</td>
                    <td className={`num ${toneOf(chgPct)}`}>{pct(t && t.close ? Number(chgPct.toFixed(2)) : r.change_pct)}</td>
                    <td className={`num ${toneOf(r.spot_change_pct)}`}>{pct(r.spot_change_pct)}</td>
                    <td className="num">
                      {r.basis === null ? '—' : (
                        <>
                          {(r.basis > 0 ? '+' : '') + fmt(r.basis)}
                          {r.basis_pct !== null && <span className="dim"> ({r.basis_pct}%)</span>}
                        </>
                      )}
                    </td>
                    <td className={`num ${toneOf(r.oi_change_pct)}`}>{pct(r.oi_change_pct)}</td>
                    <td className="num">{fmt(r.volume)}</td>
                  </tr>
                  );
                })}
              </tbody>
            </table>
            {india.gift_note && <div className="dim tiny">{india.gift_note}</div>}

            <div className="read-box">
              <div className="caps amber">Read</div>
              <div style={{ marginBottom: 6 }}>
                {lean} Positive basis means futures are priced above spot; a rising OI with a rising price usually means
                fresh longs being added.
              </div>
              {indiaRows.map((r) => {
                const prem =
                  r.basis === null
                    ? ''
                    : r.basis >= 0
                      ? `trading ${fmt(r.basis)} pts above spot`
                      : `trading ${fmt(Math.abs(r.basis))} pts below spot`;
                return (
                  <div key={r.token}>
                    <span>{r.name}</span> <span className={toneOf(r.change_pct)}>{pct(r.change_pct)}</span>
                    {prem ? ' · ' + prem : ''}
                    {r.oi_change_pct !== null ? ` · OI ${pct(r.oi_change_pct)}` : ''}
                  </div>
                );
              })}
            </div>
          </>
        )}
      </Panel>
    </div>
  );
}
