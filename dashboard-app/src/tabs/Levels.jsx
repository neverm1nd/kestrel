import { useEffect, useMemo, useState } from 'react';
import { api } from '../api.js';
import { Panel, Btn, Empty, Select } from '../components/ui.jsx';
import { signed } from '../numfmt.js';

// Read-only view of the level scanner's files. Descriptive only, not signals.

const VERDICT_TONE = {
  'Held up': 'green',
  'Worth watching': 'amber',
  'Opposite of the usual reading': 'blue',
  'No reliable edge': '',
};
const LABELS = {
  near_support: 'Near support', near_resistance: 'Near resistance', break_up: 'Break up',
  break_down: 'Break down', retest_up: 'Retest after break up', retest_down: 'Retest after break down',
  near_52w_low: 'Near 52-week low', near_52w_high: 'Near 52-week high', high_relvol: 'High relative volume',
  long_buildup_bigvol: 'Long buildup, big volume', long_buildup_ordvol: 'Long buildup, ordinary volume',
  short_buildup_bigvol: 'Short buildup, big volume', short_buildup_ordvol: 'Short buildup, ordinary volume',
  short_covering_bigvol: 'Short covering, big volume', short_covering_ordvol: 'Short covering, ordinary volume',
  long_unwinding_bigvol: 'Long unwinding, big volume', long_unwinding_ordvol: 'Long unwinding, ordinary volume',
};
const TF_LABEL = { D: 'Daily', W: 'Weekly', M: 'Monthly', '-': '-' };
const FILTERS = {
  '': () => true,
  near_support: (r, tf) => r[tf + '_near_support'] === true,
  near_resistance: (r, tf) => r[tf + '_near_resistance'] === true,
  inside: (r, tf) => r[tf + '_inside_zone'] === true,
  break_up: (r, tf) => String(r[tf + '_last_break'] || '').startsWith('break_up'),
  break_down: (r, tf) => String(r[tf + '_last_break'] || '').startsWith('break_down'),
  retest: (r, tf) => !!r[tf + '_last_retest'],
  provisional: (r, tf) => !!r[tf + '_provisional'],
  relvol: (r) => r.relvol_high === true,
  hi52: (r) => r.near_52w_high === true,
  lo52: (r) => r.near_52w_low === true,
  corp: (r) => !!r.corp_suspects,
};
const FILTER_OPTIONS = [
  ['', 'All instruments'],
  ['near_support', 'Near support'],
  ['near_resistance', 'Near resistance'],
  ['inside', 'Inside a zone'],
  ['break_up', 'Recent break up'],
  ['break_down', 'Recent break down'],
  ['retest', 'Recent retest'],
  ['provisional', 'Provisional break (unfinished bar)'],
  ['relvol', 'High relative volume'],
  ['hi52', 'Near 52-week high'],
  ['lo52', 'Near 52-week low'],
  ['corp', 'Corporate-action flag'],
];

const num = (v, d = 2) => (typeof v === 'number' && isFinite(v) ? v.toFixed(d) : '');
const str = (v) => (v === null || v === undefined ? '' : String(v));

function flags(r) {
  const f = [];
  if (r.near_52w_high) f.push('52w high');
  if (r.near_52w_low) f.push('52w low');
  if (r.relvol_high) f.push('high vol');
  if (r.corp_suspects) f.push('corp?');
  if (r.tags) f.push(String(r.tags).replace(/;/g, ', '));
  return f.join(' · ');
}

function columns(tf) {
  const z = (r, s) => r[`${tf}_${s}_zone`] || '';
  const dist = (r, s) =>
    r[`${tf}_${s}_zone`] ? `${num(r[`${tf}_${s}_dist_pct`])}% (${num(r[`${tf}_${s}_dist_atr`])})` : '';
  const touches = (r, s) =>
    r[`${tf}_${s}_zone`] ? `${r[`${tf}_${s}_touches`] ?? ''} / ${num(r[`${tf}_${s}_wtouches`], 1)}` : '';
  const ev = (v) => (v ? String(v).replace('_', ' ') : '');
  return [
    { k: 'symbol', h: 'Symbol', v: (r) => r.symbol, f: (r) => (
      <><b>{r.symbol}</b>{r.kind === 'index' && <span className="muted"> idx</span>}</>
    ) },
    { k: 'close', h: 'Close', n: 1, v: (r) => r.close, f: (r) => num(r.close) },
    { k: 'sup', h: 'Support zone', n: 1, v: (r) => z(r, 'sup'), f: (r) => z(r, 'sup') },
    { k: 'supd', h: 'Dist % (ATR)', n: 1, v: (r) => r[`${tf}_sup_dist_pct`], f: (r) => dist(r, 'sup') },
    { k: 'supt', h: 'Touches / wtd', n: 1, v: (r) => r[`${tf}_sup_wtouches`], f: (r) => touches(r, 'sup') },
    { k: 'res', h: 'Resistance zone', n: 1, v: (r) => z(r, 'res'), f: (r) => z(r, 'res') },
    { k: 'resd', h: 'Dist % (ATR)', n: 1, v: (r) => r[`${tf}_res_dist_pct`], f: (r) => dist(r, 'res') },
    { k: 'rest', h: 'Touches / wtd', n: 1, v: (r) => r[`${tf}_res_wtouches`], f: (r) => touches(r, 'res') },
    { k: 'in', h: 'Inside zone', n: 1, v: (r) => r[`${tf}_in_zone`] || '', f: (r) => str(r[`${tf}_in_zone`]) },
    { k: 'brk', h: 'Last break', v: (r) => r[`${tf}_last_break`] || '', f: (r) => ev(r[`${tf}_last_break`]) },
    { k: 'rt', h: 'Last retest', v: (r) => r[`${tf}_last_retest`] || '', f: (r) => ev(r[`${tf}_last_retest`]) },
    { k: 'prov', h: 'Provisional', v: (r) => r[`${tf}_provisional`] || '', f: (r) => ev(r[`${tf}_provisional`]) },
    { k: 'rv', h: 'Rel vol', n: 1, v: (r) => r.relvol, f: (r) => num(r.relvol) },
    { k: 'flags', h: 'Flags', v: (r) => flags(r), f: (r) => flags(r) },
  ];
}

export default function Levels() {
  const [view, setView] = useState('ins');
  const [scan, setScan] = useState(null);
  const [bt, setBt] = useState(null);
  const [ins, setIns] = useState(null);

  async function loadAll() {
    try { setScan(await api('/api/levels/scan')); } catch (e) { setScan({ available: false, hint: e.message }); }
    try { setBt(await api('/api/levels/backtest')); } catch (e) { setBt({ available: false, hint: e.message }); }
    try { setIns(await api('/api/levels/insights')); } catch { setIns({ levels: { available: false }, oi: { available: false } }); }
  }

  useEffect(() => {
    loadAll();
  }, []);

  return (
    <div className="stack">
      <div className="toolbar wrap">
        <Btn tone={view === 'ins' ? 'amber' : ''} onClick={() => setView('ins')}>Insights</Btn>
        <Btn tone={view === 'scan' ? 'amber' : ''} onClick={() => setView('scan')}>Scan</Btn>
        <Btn tone={view === 'bt' ? 'amber' : ''} onClick={() => setView('bt')}>Backtest</Btn>
        <span className="dim tiny">Descriptive only: chart structure, not buy or sell signals.</span>
        <details className="rules-drawer">
          <summary className="dim tiny">How the levels are built</summary>
          <div className="muted tiny" style={{ maxWidth: 720, lineHeight: 1.6, marginTop: 6 }}>
            <p>Descriptive only: the scanner reports chart structure and never says buy or sell.</p>
            <p>Universe: 219 NSE stocks with futures, plus NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTY NEXT 50 and SENSEX.</p>
            <p>Daily candles come from Kite, about 10 years of history. Weekly and monthly candles are built from the dailies.</p>
            <p>No look-ahead: a weekly or monthly bar counts only once it is complete. The current week or month is shown as provisional.</p>
            <p>Settings are fixed in the code and are not tuned per stock.</p>
          </div>
        </details>
        <span className="grow" />
        <Btn onClick={loadAll}>{'↻'} Reload files</Btn>
      </div>

      {view === 'ins' && <Insights ins={ins} />}
      {view === 'scan' && <Scan scan={scan} />}
      {view === 'bt' && <Backtest bt={bt} setBt={setBt} />}
    </div>
  );
}

function Insights({ ins }) {
  if (!ins) return <div className="muted">Loading...</div>;
  return (
    <>
      <Panel>
        <div>
          These findings describe how prices behaved after each pattern in the past, compared with ordinary days for the
          same stocks. They are not predictions or trade signals. Each pattern gets a verdict from fixed rules, listed at
          the bottom.
        </div>
      </Panel>
      <InsightSection title="Support, resistance and 52-week patterns" d={ins.levels} />
      <InsightSection title="Futures OI buildup patterns" d={ins.oi} />
      <Panel title="How verdicts are decided">
        {((ins.levels?.rules || ins.oi?.rules) || []).length === 0 ? (
          <span className="muted">Shown once a backtest has run.</span>
        ) : (
          ((ins.levels?.rules || ins.oi?.rules) || []).map((r, i) => <div key={i} className="rule">{r}</div>)
        )}
      </Panel>
    </>
  );
}

function InsightSection({ title, d }) {
  if (!d || !d.available) {
    return (
      <Panel title={title}>
        <div className="muted">No results yet. Run the backtest, then press Reload files.</div>
      </Panel>
    );
  }
  const chips = Object.entries(d.counts || {})
    .filter(([, n]) => n > 0)
    .map(([v, n]) => (
      <span key={v} className={`badge ${VERDICT_TONE[v] || ''}`}>
        {n} {v.toLowerCase()}
      </span>
    ));
  const notable = (d.cards || []).filter((c) => c.verdict !== 'No reliable edge');
  const quiet = (d.cards || []).filter((c) => c.verdict === 'No reliable edge');
  return (
    <Panel
      title={title}
      actions={<span className="muted tiny">{d.run || ''}{d.holdout ? ' · holdout run' : ''}</span>}
    >
      <div className="headline">{d.headline || ''}</div>
      <div className="chips">{chips}</div>
      {(d.warnings || []).map((w, i) => (
        <div key={i} className={/WARNING/.test(w) ? 'amber tiny' : 'muted tiny'}>{w}</div>
      ))}
      {(d.volume || []).length > 0 && (
        <div style={{ marginTop: 10 }}>
          <div className="caps amber">Big futures volume vs ordinary volume</div>
          {d.volume.map((v, i) => <div key={i} className="rule">{v}</div>)}
        </div>
      )}
      {notable.length > 0 && <CardGrid cards={notable} />}
      {quiet.length > 0 && (
        <details style={{ marginTop: 10 }}>
          <summary className="muted">
            {quiet.length} pattern{quiet.length > 1 ? 's' : ''} with no reliable edge: {quiet.map((c) => c.name).join(', ')}
          </summary>
          <CardGrid cards={quiet} />
        </details>
      )}
    </Panel>
  );
}

function CardGrid({ cards }) {
  return (
    <div className="card-grid">
      {cards.map((c, i) => {
        const stats = [
          `${c.events.toLocaleString()} events`,
          c.q != null ? `q ${c.q.toFixed(2)}` : '',
          c.years ? `${c.years_positive}/${c.years} years` : '',
          c.wf_years ? `${c.wf_positive}/${c.wf_years} test years` : '',
        ].filter(Boolean).join(' · ');
        return (
          <div className="mini-card" key={c.name + i}>
            <div className="mini-card-head">
              <span>{c.name}</span>
              <span className={`badge ${VERDICT_TONE[c.verdict] || ''}`}>{c.verdict}</span>
            </div>
            <div className="mini-card-body">
              {c.text}
              <div className="dim tiny" style={{ marginTop: 6 }}>{stats}</div>
            </div>
          </div>
        );
      })}
    </div>
  );
}

function Scan({ scan }) {
  const [tf, setTf] = useState('W');
  const [filter, setFilter] = useState('');
  const [kind, setKind] = useState('');
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState({ key: 'symbol', dir: 1 });
  const [selected, setSelected] = useState(null);

  const cols = useMemo(() => columns(tf), [tf]);
  const rowsAll = scan?.rows || [];

  const rows = useMemo(() => {
    const f = FILTERS[filter] || FILTERS[''];
    const q = query.trim().toUpperCase();
    const list = rowsAll.filter(
      (r) => f(r, tf) && (!kind || r.kind === kind) && (!q || String(r.symbol).toUpperCase().includes(q))
    );
    const col = cols.find((c) => c.k === sort.key) || cols[0];
    const val = (r) => {
      const v = col.v(r);
      return v === '' || v === null || v === undefined ? null : v;
    };
    list.sort((a, b) => {
      const x = val(a);
      const y = val(b);
      if (x === null && y === null) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))) * sort.dir;
    });
    return list;
  }, [rowsAll, tf, filter, kind, query, sort, cols]);

  if (!scan) return <div className="muted">Loading...</div>;
  if (!scan.available) {
    return (
      <Panel>
        <div className="muted">No scan yet. {scan.hint || ''}</div>
      </Panel>
    );
  }

  function sortBy(k) {
    setSort((s) => ({ key: k, dir: s.key === k ? -s.dir : 1 }));
  }

  const selRow = selected ? rowsAll.find((x) => x.symbol === selected) : null;

  return (
    <>
      <div className="metric-grid four">
        <Metric2 label="Scan as of" value={scan.asof} sub={scan.file} />
        <Metric2 label="Instruments" value={rowsAll.length} sub={`${rows.length} shown`} />
        <Metric2 label="Near support" value={rowsAll.filter((r) => r[tf + '_near_support'] === true).length} sub={TF_LABEL[tf]} />
        <Metric2 label="Near resistance" value={rowsAll.filter((r) => r[tf + '_near_resistance'] === true).length} sub={TF_LABEL[tf]} />
      </div>

      <div className="toolbar wrap">
        <Select value={tf} onChange={setTf} options={[['D', 'Daily'], ['W', 'Weekly'], ['M', 'Monthly']]} className="input small-input" />
        <Select value={filter} onChange={setFilter} options={FILTER_OPTIONS} className="input" />
        <Select value={kind} onChange={setKind} options={[['', 'Stocks and indices'], ['stock', 'Stocks'], ['index', 'Indices']]} className="input small-input" />
        <input className="input" placeholder="Search symbol" value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>

      <div className="split">
        <Panel title="Instruments" badge={<span className="badge amber">{rows.length}</span>} bodyClass="flush scroll-box">
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  {cols.map((c) => (
                    <th key={c.k} className={c.n ? 'num' : ''} onClick={() => sortBy(c.k)} style={{ cursor: 'pointer', whiteSpace: 'nowrap', minWidth: c.k === 'in' ? 130 : undefined }}>
                      {c.h}
                      {sort.key === c.k ? (sort.dir > 0 ? ' ▲' : ' ▼') : ''}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 && (
                  <tr><td colSpan={cols.length} className="muted">No instruments match.</td></tr>
                )}
                {rows.map((r) => (
                  <tr key={r.symbol} className={`${r.symbol === selected ? 'selected' : ''} clickable`} onClick={() => setSelected(r.symbol)}>
                    {cols.map((c) => (
                      <td key={c.k} className={c.n ? 'num' : ''}>{c.f(r)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel title={selRow ? `${selRow.symbol} as of ${selRow.asof}` : 'Details'} bodyClass="scroll-box">
          {selRow ? <Detail r={selRow} /> : <Empty>Click a row to see all timeframes</Empty>}
        </Panel>
      </div>
    </>
  );
}

function Metric2({ label, value, sub }) {
  return (
    <div className="metric">
      <div className="metric-label">{label}</div>
      <div className="metric-value small">{value ?? '--'}</div>
      <div className="metric-sub">{sub}</div>
    </div>
  );
}

function Detail({ r }) {
  const yes = (b) => (b === true ? 'yes' : b === false ? 'no' : '');
  const Line = ({ k, v }) => (
    <tr>
      <td>{k}</td>
      <td>{v === '' || v === null || v === undefined ? <span className="muted">-</span> : v}</td>
    </tr>
  );
  const side = (tf, s) =>
    r[`${tf}_${s}_zone`] ? (
      <>
        <Line k={s === 'sup' ? 'Support zone' : 'Resistance zone'} v={r[`${tf}_${s}_zone`]} />
        <Line k="  distance" v={`${num(r[`${tf}_${s}_dist_pct`])}% / ${num(r[`${tf}_${s}_dist_atr`])} ATR`} />
        <Line k="  pivots / touches / weighted" v={`${r[`${tf}_${s}_pivots`] ?? ''} / ${r[`${tf}_${s}_touches`] ?? ''} / ${num(r[`${tf}_${s}_wtouches`], 1)}`} />
        <Line k="  last touch" v={r[`${tf}_${s}_last_touch`] || ''} />
        <Line k="  volume at touches" v={num(r[`${tf}_${s}_touch_relvol`])} />
      </>
    ) : (
      <Line k={s === 'sup' ? 'Support zone' : 'Resistance zone'} v="" />
    );

  return (
    <>
      <table className="mini-table">
        <tbody>
          <Line k="Close" v={num(r.close)} />
          <Line k="Daily ATR" v={`${num(r.atr_d)} (${num(r.atr_pct)}%)`} />
          <Line k="Relative volume" v={num(r.relvol)} />
          <Line k="52-week high / low" v={`${num(r.high_52w)} / ${num(r.low_52w)}`} />
          <Line k="Volume profile peak (approx.)" v={r.profile_poc_approx != null ? `${num(r.profile_poc_approx)} (${num(r.profile_poc_dist_pct)}%)` : ''} />
          <Line k="Tags" v={String(r.tags || '').replace(/;/g, ', ')} />
          {r.kind === 'stock' && (
            <>
              <Line k="Unexplained jumps" v={r.corp_suspects ? <span className="amber">{r.corp_suspects}</span> : 'none'} />
              <Line k="History used from" v={r.history_from || 'full'} />
            </>
          )}
        </tbody>
      </table>
      {['D', 'W', 'M'].map((tf) => (
        <div key={tf}>
          <div className="caps amber" style={{ margin: '10px 0 4px' }}>
            {TF_LABEL[tf]} <span className="muted">(ATR {num(r[tf + '_atr'])}, {r[tf + '_zones'] ?? 0} zones)</span>
          </div>
          <table className="mini-table">
            <tbody>
              {side(tf, 'sup')}
              {side(tf, 'res')}
              <Line k="Inside zone" v={r[tf + '_in_zone'] ? `${r[tf + '_in_zone']} (${r[tf + '_in_zone_pivots'] ?? ''} pivots)` : 'no'} />
              <Line k="Near support / near resistance" v={`${yes(r[tf + '_near_support'])} / ${yes(r[tf + '_near_resistance'])}`} />
              <Line k="Last break" v={r[tf + '_last_break'] || ''} />
              <Line k="Last retest" v={r[tf + '_last_retest'] || ''} />
              {tf !== 'D' && <Line k="Provisional (unfinished bar)" v={r[tf + '_provisional'] || ''} />}
            </tbody>
          </table>
        </div>
      ))}
    </>
  );
}

function Backtest({ bt, setBt }) {
  const [h, setH] = useState(20);

  async function loadRun(name) {
    try {
      setBt(await api('/api/levels/backtest?run=' + encodeURIComponent(name)));
    } catch {
      // Keep the current run.
    }
  }

  if (!bt) return <div className="muted">Loading...</div>;
  if (!bt.available) {
    return (
      <Panel title="Backtest">
        <div className="muted">No backtest yet. {bt.hint || ''}</div>
      </Panel>
    );
  }

  const summary = (bt.summary || []).filter((r) => r.horizon === h).sort((a, b) => (a.q ?? 9) - (b.q ?? 9));
  const vol = (bt.volume_effect || []).filter((r) => r.horizon === h);
  const wf = bt.walkforward || [];
  const yr = bt.by_year || [];
  const years = [...new Set(yr.map((r) => r.year))].sort();
  const keys = [...new Set(yr.map((r) => r.label + '|' + r.tf))].sort();
  const cell = {};
  yr.forEach((r) => {
    cell[r.label + '|' + r.tf + '|' + r.year] = r;
  });
  const qTone = (q) => (typeof q !== 'number' ? 'muted' : q < 0.05 ? 'up' : q < 0.1 ? 'amber' : 'muted');
  const pair = (a, b, d = 2) => (
    <>
      {num(a, d)} <span className="muted">/ {num(b, d)}</span>
    </>
  );

  return (
    <>
      <div className="toolbar wrap">
        <Select value={bt.run} onChange={loadRun} options={(bt.runs || []).slice().reverse().map((n) => [n, n])} className="input run-select" />
        <Select value={String(h)} onChange={(v) => setH(Number(v))} options={[['5', '5-day horizon'], ['20', '20-day horizon'], ['60', '60-day horizon']]} className="input small-input" />
        {bt.holdout && <span className="badge amber">HOLDOUT RUN</span>}
      </div>

      <Panel title={bt.title || bt.run}>
        <ul className="bullets">
          {(bt.meta || []).map((l, i) => (
            <li key={i} className={/WARNING/.test(l) ? 'amber' : ''}>{l}</li>
          ))}
        </ul>
      </Panel>

      <Panel
        title="Labels vs matched baseline"
        actions={<span className="muted tiny">Moves in ATRs, signed toward each label's hypothesis. q under 0.05 is shown green; above 0.1 treat as noise.</span>}
        bodyClass="flush scroll-box"
      >
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Label</th>
                <th>TF</th>
                <th className="num">Events</th>
                <th className="num">Stocks</th>
                <th className="num">Event / baseline</th>
                <th className="num">Difference [95% CI]</th>
                <th className="num">q</th>
                <th className="num">Hit event / base</th>
                <th className="num">Hold event / base</th>
                <th>Beats cost</th>
              </tr>
            </thead>
            <tbody>
              {summary.map((r, i) => (
                <tr key={i}>
                  <td>{LABELS[r.label] || r.label}</td>
                  <td>{TF_LABEL[r.tf] || r.tf}</td>
                  <td className="num">{r.n_events ?? ''}</td>
                  <td className="num">{r.n_instruments ?? ''}</td>
                  <td className="num">{pair(r.mean_event, r.mean_baseline)}</td>
                  <td className="num">
                    {num(r.diff)} <span className="muted">[{num(r.ci_lo)}, {num(r.ci_hi)}]</span>
                  </td>
                  <td className={`num ${qTone(r.q)}`}>{num(r.q, 3)}</td>
                  <td className="num">{pair(r.hit_event, r.hit_baseline)}</td>
                  <td className="num">{pair(r.hold_event, r.hold_baseline)}</td>
                  <td>{r.exceeds_cost === true ? 'yes' : 'no'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      {vol.length > 0 && (
        <Panel
          title="Does exceptional volume add anything?"
          actions={<span className="muted tiny">Big-volume version minus ordinary-volume version of each pattern</span>}
          bodyClass="flush scroll-box"
        >
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Pattern</th>
                  <th className="num">Big vol events</th>
                  <th className="num">Ordinary events</th>
                  <th className="num">Big / ordinary</th>
                  <th className="num">Difference [95% CI]</th>
                  <th className="num">q</th>
                </tr>
              </thead>
              <tbody>
                {vol.map((r, i) => (
                  <tr key={i}>
                    <td>{String(r.pattern).replace('_', ' ')}</td>
                    <td className="num">{r.n_bigvol}</td>
                    <td className="num">{r.n_ordvol}</td>
                    <td className="num">{pair(r.mean_bigvol, r.mean_ordvol)}</td>
                    <td className="num">
                      {num(r.diff)} <span className="muted">[{num(r.ci_lo)}, {num(r.ci_hi)}]</span>
                    </td>
                    <td className={`num ${qTone(r.q)}`}>{num(r.q, 3)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      )}

      <div className="grid-2">
        <Panel title="Walk-forward test years (20-day)" bodyClass="flush scroll-box">
          {wf.length ? (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Label</th>
                    <th>TF</th>
                    <th className="num">Years</th>
                    <th className="num">Positive</th>
                    <th className="num">Mean diff</th>
                  </tr>
                </thead>
                <tbody>
                  {wf.map((r, i) => (
                    <tr key={i}>
                      <td>{LABELS[r.label] || r.label}</td>
                      <td>{TF_LABEL[r.tf] || r.tf}</td>
                      <td className="num">{r.test_years}</td>
                      <td className="num">{r.years_positive}</td>
                      <td className="num">{num(r.mean_test_diff_h20)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="muted pad">No walk-forward results in this run (holdout runs have none).</div>
          )}
        </Panel>

        <Panel title="By year: event minus baseline (20-day)" bodyClass="flush scroll-box">
          {keys.length ? (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Label</th>
                    <th>TF</th>
                    {years.map((y) => <th key={y} className="num">{y}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {keys.map((k) => {
                    const [label, tf] = k.split('|');
                    return (
                      <tr key={k}>
                        <td>{LABELS[label] || label}</td>
                        <td>{TF_LABEL[tf] || tf}</td>
                        {years.map((y) => {
                          const c = cell[k + '|' + y];
                          const d =
                            c && typeof c.mean_event_h20 === 'number' && typeof c.mean_baseline_h20 === 'number'
                              ? c.mean_event_h20 - c.mean_baseline_h20
                              : null;
                          return (
                            <td key={y} className="num" title={c ? c.n_events + ' events' : ''}>
                              {d === null ? '' : signed(d, 2)}
                            </td>
                          );
                        })}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : null}
        </Panel>
      </div>
    </>
  );
}
