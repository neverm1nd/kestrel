import { useCallback, useEffect, useState } from 'react';
import { spotVsMaxPain, ivRv } from '../levels.js';
import { api } from '../api.js';
import { Panel, Metric } from '../components/ui.jsx';
import { isOutlier } from './OIScanner.jsx';
import { fmtDate } from '../dates.js';

// Each factor votes +1 bullish, -1 bearish, 0 neutral, null = no data.
// The weights depend on India VIX (the regime). The bias is the weighted average
// of the votes that have data, so a missing factor drops out and the rest re-weight.
const REFRESH_MS = 60000;
const LEAN = 0.25; // weighted average needed to call a lean either way
const MOVE_PCT = 0.25; // a % move smaller than this counts as flat
const PCR_HI = 1.1; // put/call OI ratio above this reads bullish (see Guide tab)
const PCR_LO = 0.9;
const PCR_DELTA = 0.02; // a PCR change of this size or more between refreshes counts as a move
const MAX_PAIN_PCT = 0.3; // spot this far from max pain counts as a pull toward it
const PIN_BOOST = 2; // weight multiplier for spot vs max pain in the pinning window
const BREADTH_LEAN = 0.25; // heavyweight OI breadth (-1 to +1) this far from zero votes
const QUAD_LABEL = {
  long_buildup: 'Long buildup',
  short_buildup: 'Short buildup',
  short_covering: 'Short covering',
  long_unwinding: 'Long unwinding',
  flat: 'Flat',
};
const VIX_LOW = 13; // below this: range / mean-reversion
const VIX_HIGH = 16; // above this: trending / momentum

// Regime weights, in percent. Each set adds up to 100.
const REGIMES = {
  low: {
    label: 'LOW VIX · RANGE',
    weights: { maxpain: 30, pcr: 30, oi: 20, fiiFut: 10, gfut: 10, gidx: 0, fiiCash: 0 },
  },
  normal: {
    label: 'NORMAL VIX · BALANCED',
    weights: { fiiFut: 25, pcr: 20, oi: 20, gfut: 15, maxpain: 10, fiiCash: 10, gidx: 0 },
  },
  high: {
    label: 'HIGH VIX · TRENDING',
    weights: { fiiFut: 30, gfut: 25, oi: 25, gidx: 10, pcr: 10, maxpain: 0, fiiCash: 0 },
  },
};

const isNum = (x) => typeof x === 'number' && Number.isFinite(x);
const rowsOf = (x) => (Array.isArray(x) ? x : x?.rows || []);
const avg = (xs) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
const band = (x, t) => (!isNum(x) ? null : x > t ? 1 : x < -t ? -1 : 0);
const sgn = (x) => (!isNum(x) ? null : x > 0 ? 1 : x < 0 ? -1 : 0);
const voteLabel = (v) => (v === null ? 'n/a' : v > 0 ? 'Bullish' : v < 0 ? 'Bearish' : 'Neutral');
const voteTone = (v) => (v === null ? 'dim' : v > 0 ? 'up' : v < 0 ? 'down' : 'neutral');
const fmtPts = (x) => (isNum(x) ? x.toLocaleString('en-IN', { maximumFractionDigits: 0 }) : '--');

// The one max pain figure for the page, in the order the Volatility edge card uses: live chain, the straddle
// snapshot, then Prev Close. Every max pain reading takes it from here so they cannot disagree.
export function maxPainSource(live, straddle, prevClose) {
  if (isNum(live?.max_pain)) return { value: live.max_pain, source: 'live', label: 'live chain' };
  if (isNum(straddle?.max_pain)) return { value: straddle.max_pain, source: 'straddle', label: 'straddle snapshot' };
  if (isNum(prevClose?.max_pain)) return { value: prevClose.max_pain, source: 'prev', label: `Prev Close ${fmtDate(prevClose.day)}` };
  return null;
}

// Strategy regime from the bias score and IV minus RV (vol points). Gaps have no tag.
const TAG_BAND = 0.25; // |bias| at or above this is a directional call (same as LEAN: no dead zone)
const SPREAD_SELL = 1.5; // IV - RV must exceed this to sell premium with no bias
export function regimeTag(score, spread) {
  if (score === null || spread === null) return null;
  const a = Math.abs(score);
  if (a < LEAN && spread > SPREAD_SELL) return { label: 'SELL PREMIUM', note: 'Iron condor or strangle', tone: 'up' };
  if (a >= LEAN && spread > 0) return { label: 'CREDIT SPREADS', note: 'Sell the side the bias is against', tone: 'up' };
  if (a >= TAG_BAND && spread <= 0) return { label: 'DEBIT / DIRECTIONAL', note: 'Options are cheap, buy the bias', tone: 'down' };
  if (a < LEAN && spread <= 0) return { label: 'NO-TRADE / CHOP', note: 'No edge from premium or direction', tone: 'down' };
  return { label: 'NO CLEAR TAG', note: 'Between the rules', tone: 'neutral' };
}
const pctText = (x) => (isNum(x) ? (x > 0 ? '+' : '') + x.toFixed(2) + '%' : '--');
const crText = (x) => (isNum(x) ? (x > 0 ? '+' : '') + Math.round(x).toLocaleString('en-IN') + ' cr' : '--');
const signed = (x, digits = 0) => (isNum(x) ? (x > 0 ? '+' : '') + x.toFixed(digits) : '--');

function regimeOf(vix) {
  if (!isNum(vix)) return { key: 'normal', ...REGIMES.normal, note: 'VIX unavailable, using normal weights' };
  if (vix < VIX_LOW) return { key: 'low', ...REGIMES.low };
  if (vix <= VIX_HIGH) return { key: 'normal', ...REGIMES.normal };
  return { key: 'high', ...REGIMES.high };
}

// Share of the score for each factor that has data, rounded so the shares add to exactly 100.
// Factors without data get null, so the displayed weights always match the bias.
export function factorShares(factors) {
  const usable = factors.map((f) => f.weight > 0 && f.vote !== null);
  const total = factors.reduce((s, f, i) => s + (usable[i] ? f.weight : 0), 0);
  if (!total) return factors.map(() => null);
  const raw = factors.map((f, i) => (usable[i] ? (f.weight / total) * 100 : null));
  const out = raw.map((r) => (r === null ? null : Math.floor(r)));
  let rest = 100 - out.reduce((s, v) => s + (v ?? 0), 0);
  const order = raw
    .map((r, i) => i)
    .filter((i) => raw[i] !== null)
    .sort((a, b) => raw[b] - out[b] - (raw[a] - out[a]));
  for (const i of order) {
    if (rest <= 0) break;
    out[i] += 1;
    rest -= 1;
  }
  return out;
}

// Weighted average over the factors that have a reading. Missing factors (n/a, e.g. the option chain
// before Kite login) drop out and the rest are re-normalised, so the score still calculates.
// coverage is the share of the regime's weight that has data.
export function biasOf(factors) {
  const active = factors.filter((f) => f.weight > 0);
  const used = active.filter((f) => f.vote !== null);
  const totalW = active.reduce((s, f) => s + f.weight, 0);
  if (used.length === 0) {
    return { label: 'NO DATA', tone: 'dim', score: null, used: 0, coverage: 0 };
  }
  const wsum = used.reduce((s, f) => s + f.weight, 0);
  const coverage = totalW ? Math.round((wsum / totalW) * 100) : 0;
  const score = used.reduce((s, f) => s + f.weight * f.vote, 0) / wsum;
  if (score >= LEAN) return { label: 'BULLISH LEAN', tone: 'up', score, used: used.length, coverage };
  if (score <= -LEAN) return { label: 'BEARISH LEAN', tone: 'down', score, used: used.length, coverage };
  return { label: 'MIXED / NEUTRAL', tone: 'neutral', score, used: used.length, coverage };
}

// Live feeds get 5 seconds. A slow feed shows as missing data instead of holding up the whole screen.
const LIVE_TIMEOUT_MS = 5000;
const timed = (p) =>
  Promise.race([p, new Promise((_, rej) => setTimeout(() => rej(new Error('timeout')), LIVE_TIMEOUT_MS))]);

// Minutes since midnight in India, for the pre-open check.
function istMinutes() {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date());
  const h = Number(parts.find((x) => x.type === 'hour').value);
  const m = Number(parts.find((x) => x.type === 'minute').value);
  return h * 60 + m;
}
const MARKET_OPEN_MIN = 9 * 60 + 15;

export default function DayTrend() {
  const [state, setState] = useState(null); // { factors, regime, context }
  const [refreshed, setRefreshed] = useState('');
  const [cachedAt, setCachedAt] = useState('');
  const [scanning, setScanning] = useState(false);
  const [scanMsg, setScanMsg] = useState('');

  // First paint: the last saved view, straight from the server (no feeds are called).
  useEffect(() => {
    api('/api/day-trend')
      .then((r) => {
        if (r?.view) {
          setState(r.view);
          setCachedAt(r.last_updated || '');
        }
      })
      .catch(() => {});
  }, []);

  const load = useCallback(async () => {
    const [glob, gfut, fiiBoard, nearest, oi, news, upcoming, snap, volEdge, breadthRes, ctxRes, expiryRes, catRes] = await Promise.allSettled([
      timed(api('/api/market/global')),
      timed(api('/api/market/global-futures')),
      timed(api('/api/fii-dii')),
      timed(api('/api/engine/nearest-expiry?underlying=NIFTY')),
      timed(api('/api/scanner/oi/results')),
      timed(api('/api/market/news')),
      timed(api('/api/market/upcoming')),
      timed(api('/api/live/snapshot')),
      timed(api('/api/volatility/edge')),
      timed(api('/api/breadth/latest')),
      timed(api('/api/market/option-context')),
      timed(api('/api/expiry/status')),
      timed(api('/api/catalysts/flag')),
    ]);
    const val = (r) => (r.status === 'fulfilled' ? r.value : null);
    const breadth = val(breadthRes)?.latest || null;
    const brScore = isNum(breadth?.breadth) ? breadth.breadth : null;
    const brVote = brScore === null ? null : brScore >= BREADTH_LEAN ? 1 : brScore <= -BREADTH_LEAN ? -1 : 0;

    // Option chain needs the nearest expiry first.
    let chain = null;
    const expiry = val(nearest)?.expiry;
    if (expiry) {
      try {
        chain = await timed(api(`/api/option-chain?underlying=NIFTY&expiry=${expiry}&window=12`));
      } catch {
        chain = null;
      }
    }

    // Live India VIX from the snapshot. A zero means no live quote, so fall back to the VIX close
    // that the Volatility edge card uses. Zero must never reach the regime classifier.
    const liveVix = val(snap)?.india_vix;
    const volIv = val(volEdge)?.iv;
    const vix = isNum(liveVix) && liveVix > 0 ? liveVix : isNum(volIv) && volIv > 0 ? volIv : null;
    const regime = regimeOf(vix);

    const board = val(fiiBoard);
    const a = board?.analytics;
    const fo = board?.fo;
    const globalAvg = avg(rowsOf(val(glob)).map((r) => r.change_pct).filter(isNum));
    const gfutAvg = avg(rowsOf(val(gfut)).map((r) => r.change_pct).filter(isNum));
    const fii5 = a?.days ? a.windows?.['5d']?.fii_net : null;
    const futNet = fo?.days ? fo.fut_net : null;
    const futChg5 = fo?.days && isNum(fo.fut_change_5d) ? fo.fut_change_5d : null;

    // Stored history (server): today's PCR with 15-minute and 1-hour changes, and the previous close's levels.
    // Live PCR is the chain when Kite is on, else today's stored reading. Before the open, the previous close
    // is shown for reference and does not vote.
    const ctx = val(ctxRes);
    const expiryStatus = val(expiryRes);
    const niftyExp = expiryStatus?.expiries?.find((e) => e.underlying === 'NIFTY');
    const pinBoost = niftyExp?.pinning ? PIN_BOOST : 1;
    const pcr = isNum(chain?.pcr) ? chain.pcr : isNum(ctx?.live?.pcr) ? ctx.live.pcr : null;
    const pcrClose = isNum(ctx?.prev_close?.pcr) ? ctx.prev_close.pcr : null;
    const pcrDelta = isNum(ctx?.delta_15m) ? ctx.delta_15m : null;
    const pcrDelta60 = isNum(ctx?.delta_60m) ? ctx.delta_60m : null;
    const pcrLevel = pcr === null ? null : pcr > PCR_HI ? 1 : pcr < PCR_LO ? -1 : 0;
    const pcrMove = pcrDelta === null ? null : pcrDelta > PCR_DELTA ? 1 : pcrDelta < -PCR_DELTA ? -1 : 0;
    const pcrVotes = [pcrLevel, pcrMove].filter((v) => v !== null);

    // One chain reading for max pain, its spot and the walls, so this matches Dashboard and Proposals.
    const liveChain = ctx?.live || null;
    const mpPct = spotVsMaxPain(val(snap)?.nifty_spot, liveChain?.max_pain);
    const mp = maxPainSource(liveChain, val(volEdge)?.straddle, ctx?.prev_close);

    // Only outliers count: a clear move in price and in OI, not a near-zero flip.
    const oiRows = rowsOf(val(oi));
    const outl = oiRows.filter(isOutlier);
    const longB = outl.filter((r) => r.signal === 'long_buildup').length;
    const shortB = outl.filter((r) => r.signal === 'short_buildup').length;
    const oiVotes = longB + shortB;
    const oiVote =
      oiRows.length === 0
        ? null
        : oiVotes < 3
          ? 0
          : Math.max(longB, shortB) / oiVotes >= 0.6
            ? longB > shortB ? 1 : -1
            : 0;
    // Factor 7 combines the outlier vote with the heavyweight breadth vote.
    // Pre-open (before 09:15 IST), or no intraday OI change anywhere: the factor is not voting.
    // It drops out of the vote and the remaining factors re-normalise. It is not counted as neutral.
    const brRows = breadth?.rows || [];
    const oiDeltas = [...oiRows.map((r) => r.oi_change_pct), ...brRows.map((r) => r.oi_pct)].filter(isNum);
    const preOpen = istMinutes() < MARKET_OPEN_MIN || (oiDeltas.length > 0 && oiDeltas.every((v) => v === 0));
    const oiCombined = preOpen ? [] : [oiVote, brVote].filter((v) => v !== null);

    const list = [
      {
        key: 'gidx',
        name: 'Global indices',
        reading: pctText(globalAvg) + ' avg across markets',
        vote: band(globalAvg, MOVE_PCT),
      },
      {
        key: 'gfut',
        name: 'Global futures',
        reading: pctText(gfutAvg) + ' avg',
        vote: band(gfutAvg, MOVE_PCT),
      },
      {
        key: 'fiiCash',
        name: 'FII cash flow (5 days)',
        reading: crText(fii5) + (a?.latest?.date ? ' · to ' + fmtDate(a.latest.date) : ''),
        vote: sgn(fii5),
      },
      {
        key: 'fiiFut',
        name: 'FII index futures change (5 days)',
        reading:
          futChg5 === null
            ? 'no 5-day change yet'
            : `${signed(futChg5)} contracts over 5 days${futNet === null ? '' : ` · level ${signed(futNet)}`}`,
        vote: sgn(futChg5),
      },
      {
        key: 'pcr',
        name: 'NIFTY PCR + change',
        reading:
          pcr === null
            ? pcrClose === null
              ? 'no option chain'
              : `${pcrClose.toFixed(2)} · Prev Close (no live reading yet)`
            : pcr.toFixed(2) +
              (pcrDelta === null ? ' · Δ15m needs two readings' : ` · Δ15m ${signed(pcrDelta, 3)}`) +
              (pcrDelta60 === null ? '' : ` · Δ1h ${signed(pcrDelta60, 3)}`),
        // Level and change are averaged when both exist.
        vote: pcrVotes.length ? avg(pcrVotes) : null,
      },
      {
        key: 'maxpain',
        name: 'Spot vs max pain (NIFTY)',
        reading: isNum(mpPct)
          ? pctText(mpPct) + ' from max pain (chain ' + (liveChain?.ts?.slice(11, 16) || 'stored') + ')'
          : mp
            ? `Max pain ${fmtPts(mp.value)} · ${mp.label} · no live spot check`
            : 'no option chain',
        // Spot above max pain leans down into expiry, per the Guide tab.
        vote: isNum(mpPct) ? band(-mpPct, MAX_PAIN_PCT) : null,
      },
      {
        key: 'oi',
        name: 'OI outliers + heavyweight breadth',
        reading: preOpen
          ? 'Pre-open: excluded from the vote until OI moves'
          : (oiRows.length ? `${longB} long · ${shortB} short outliers` : 'outliers not scanned yet') +
            (brScore === null
              ? ' · heavyweights not scanned yet'
              : ` · heavyweights ${signed(brScore, 2)}`),
        // Outliers need at least 3, and 60% must agree. Breadth needs 6 of the 10 heavyweights.
        vote: oiCombined.length ? avg(oiCombined) : null,
        action: 'scan',
      },
    ].map((f) => ({
      ...f,
      // 0 and 1 DTE after 12:30 IST: the pinning window. Spot vs max pain gets double weight.
      weight: (regime.weights[f.key] ?? 0) * (f.key === 'maxpain' ? pinBoost : 1),
    }));

    const view = {
      factors: list,
      regime,
      context: {
        vix: isNum(vix) ? vix : null,
        highNews: rowsOf(val(news)).filter((n) => n.impact === 'high').length,
        events: rowsOf(val(upcoming)).length,
      },
      vol: val(volEdge),
      breadth,
      prevClose: ctx?.prev_close || null,
      live: liveChain,
      expiry: expiryStatus,
      pinBoost,
      catalyst: val(catRes),
    };
    setState(view);
    setCachedAt('');
    // Keep this view on the server, so the next page load shows it at once.
    api('/api/day-trend/view', { method: 'POST', body: view }).catch(() => {});

    // Record this read on the server, so trades logged later can copy the read in effect at their entry.
    const bias0 = biasOf(list);
    const spread0 = ivRv(val(volEdge)?.iv, val(volEdge)?.rv30).spread;
    const tag0 = regimeTag(bias0.score, spread0);
    api('/api/daytrend/snapshot', {
      method: 'POST',
      body: {
        score: bias0.score,
        label: bias0.label,
        regime: regime.key,
        regime_label: regime.label,
        vix: isNum(vix) ? vix : null,
        iv_rv_spread: spread0,
        strategy_tag: tag0 ? tag0.label : null,
        factors: list.map((f) => ({ key: f.key, name: f.name, weight: f.weight, vote: f.vote })),
      },
    }).catch(() => {});

    setRefreshed(new Date().toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata' }) + ' IST');
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, REFRESH_MS);
    return () => clearInterval(id);
  }, [load]);

  const scanNow = async () => {
    setScanning(true);
    setScanMsg('');
    try {
      await api('/api/breadth/scan', { method: 'POST' });
      setScanMsg('Scan done');
    } catch (e) {
      setScanMsg('Scan failed: ' + e.message);
    } finally {
      setScanning(false);
      load();
    }
  };

  if (!state) return <Panel><div className="muted">Loading the day's inputs...</div></Panel>;

  const { factors, regime, context, vol, breadth, prevClose, expiry, pinBoost, catalyst, live } = state;
  const bias = biasOf(factors);
  const active = factors.filter((f) => f.weight > 0).length;
  const shares = factorShares(factors);
  const score = bias.score;
  const spread = ivRv(vol?.iv, vol?.rv30).spread;
  const tag = regimeTag(score, spread);
  const st = vol?.straddle;
  const mpCard = maxPainSource(live, st, prevClose);

  return (
    <div className="stack">
      {catalyst?.high_event_risk && (
        <Panel title="Event risk">
          <div>
            <span className="badge red">HIGH EVENT RISK · IV CRUSH / GAP WARNING</span>
          </div>
          <div className="muted tiny">
            {catalyst.events.map((e) => `${e.kind}: ${e.title} in ${e.hours_away}h`).join(' · ')}
          </div>
        </Panel>
      )}

      <Panel title="Expiry">
        <div className="metric-grid four">
          {(expiry?.expiries || []).map((e) => (
            <Metric
              key={e.underlying}
              label={`${e.underlying} DTE`}
              value={e.dte === null ? '--' : e.dte === 0 ? '0 · expiry day' : `${e.dte}`}
              sub={
                e.expiry
                  ? `${fmtDate(e.expiry)}${e.pinning ? ' · pinning window' : ''}`
                  : 'needs Kite login'
              }
            />
          ))}
        </div>
        {expiry?.alert?.active && (
          <div className="red-text">
            Gamma / expiry alert: {expiry.alert.reasons.join('; ')}.
          </div>
        )}
        {pinBoost > 1 && (
          <div className="muted tiny">
            Pinning window: spot vs max pain is weighted {pinBoost}× for 0 and 1 DTE after 12:30 IST.
          </div>
        )}
      </Panel>

      <Panel title="Volatility edge">
        <div className="metric-grid four">
          <Metric label="IV (India VIX)" value={isNum(context?.vix) ? context.vix.toFixed(2) : '--'} sub="30-day implied, same reading as Day bias" />
          <Metric label="RV (NIFTY 30-day)" value={isNum(vol?.rv30) ? vol.rv30.toFixed(2) : '--'} sub="realised, annualised" />
          <Metric
            label="IV - RV"
            value={spread === null ? '--' : (spread > 0 ? '+' : '') + spread.toFixed(2)}
            valueTone={spread === null ? 'dim' : spread > 0 ? 'up' : 'down'}
            sub="vol points"
          />
          <Metric
            label="IV percentile"
            value={isNum(vol?.ivp) ? vol.ivp.toFixed(0) + '%' : '--'}
            sub={vol?.ivp_samples ? `of last ${vol.ivp_samples} sessions` : 'needs history'}
          />
        </div>
        <div className="metric-grid four">
          <Metric
            label="Strategy regime"
            value={tag ? tag.label : '--'}
            valueTone={tag ? tag.tone : 'dim'}
            small
            sub={tag ? tag.note : 'needs bias and IV - RV'}
          />
          <Metric
            label="1-SD move (ATM straddle)"
            value={st?.expected_move ? `±${fmtPts(st.expected_move)} pts` : '--'}
            sub={st?.expected_move ? `${fmtPts(st.lower)} to ${fmtPts(st.upper)}` : 'captured at 09:20 or on Sync all'}
          />
          <Metric
            label="Max pain"
            value={mpCard ? fmtPts(mpCard.value) : '--'}
            sub={
              mpCard?.source === 'live'
                ? `chain ${live.ts?.slice(11, 16) || ''}`
                : mpCard?.source === 'straddle'
                  ? st.max_pain_inside === undefined ? '' : st.max_pain_inside ? 'inside the range' : 'outside the range'
                  : mpCard?.source === 'prev' ? `Prev Close ${fmtDate(prevClose.day)}` : ''
            }
          />
          <Metric
            label="Call / put wall"
            value={
              isNum(live?.call_wall) || isNum(live?.put_wall)
                ? `${fmtPts(live.call_wall)} / ${fmtPts(live.put_wall)}`
                : isNum(st?.call_wall) || isNum(st?.put_wall)
                ? `${fmtPts(st.call_wall)} / ${fmtPts(st.put_wall)}`
                : isNum(prevClose?.call_wall) || isNum(prevClose?.put_wall)
                  ? `${fmtPts(prevClose.call_wall)} / ${fmtPts(prevClose.put_wall)}`
                  : '--'
            }
            sub={
              isNum(live?.put_wall) || isNum(live?.call_wall)
                ? `chain ${live.ts?.slice(11, 16) || ''}`
                : st?.call_wall_inside !== undefined
                ? `call wall ${st.call_wall_inside ? 'inside' : 'outside'} · put wall ${st.put_wall_inside ? 'inside' : 'outside'}`
                : prevClose
                  ? `Prev Close ${fmtDate(prevClose.day)}`
                  : ''
            }
          />
        </div>
        <div className="muted tiny">
          {st
            ? `Straddle ${fmtPts(st.straddle)} pts at ${st.atm_strike} (${st.source === '0920' ? '09:20 capture' : 'Sync all'}, ${st.captured_at?.slice(11, 16) || ''}). The 1-SD move is 0.8 × straddle.`
            : 'No straddle captured today yet. It is taken at 09:20 IST on trading days, or on Sync all.'}
        </div>
      </Panel>

      <Panel
        title="Day bias"
        actions={<span className="muted tiny">{refreshed ? `Refreshed ${refreshed}` : cachedAt ? `Showing saved view from ${cachedAt.replace('T', ' ')}, refreshing` : 'Loading'}</span>}
      >
        <div className="metric-grid four">
          <Metric
            label="Bias"
            value={bias.label}
            valueTone={bias.tone}
            small
          />
          <Metric
            label="Score"
            value={bias.score === null ? '--' : (bias.score > 0 ? '+' : '') + bias.score.toFixed(2)}
            sub={`range -1 to +1 · lean needs ±${LEAN}`}
          />
          <Metric
            label="Regime"
            value={regime.label}
            small
            sub={context.vix === null ? regime.note : `India VIX ${context.vix.toFixed(2)}`}
          />
          <Metric
            label="Factors used"
            value={`${bias.used} of ${active}`}
            sub={bias.coverage === undefined ? '' : `${bias.coverage}% of regime weight has data`}
          />
        </div>
        <div className="muted tiny">
          {context.highNews} high-impact news · {context.events} events ahead
        </div>
      </Panel>

      <Panel title="Factors">
        <table className="data-table">
          <thead>
            <tr>
              <th>Factor</th>
              <th title="Share of the score among factors with data. Sums to 100%.">Weight (with data)</th>
              <th>Reading</th>
              <th>Vote</th>
            </tr>
          </thead>
          <tbody>
            {factors.map((f, i) => (
              <tr key={f.key}>
                <td className="strong">{f.name}</td>
                <td className={shares[i] === null ? 'dim' : ''}>
                  {shares[i] === null ? (f.weight > 0 ? 'no data' : 'off') : `${shares[i]}%`}
                </td>
                <td className="muted">
                  {f.reading}
                  {f.action === 'scan' && (
                    <>
                      {' '}
                      <button type="button" className="btn small" onClick={scanNow} disabled={scanning}>
                        {scanning ? 'Scanning...' : 'Scan now'}
                      </button>
                      {scanMsg && <span className="tiny"> {scanMsg}</span>}
                    </>
                  )}
                </td>
                <td className={voteTone(f.vote)}>{voteLabel(f.vote)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <Panel
        title="Index heavyweights: OI breadth"
        actions={
          <span className="muted tiny">
            {breadth
              ? `${breadth.source} scan ${breadth.captured_at?.slice(11, 16) || ''}`
              : 'no scan yet today'}
          </span>
        }
      >
        {breadth ? (
          <>
            <div className="muted tiny">
              Breadth {isNum(breadth.breadth) ? signed(breadth.breadth, 2) : '--'} from {breadth.names_with_data} of 10 heavyweights.
              Quadrants use price against the previous close and OI against the last saved session.
            </div>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Weight</th>
                  <th>Price</th>
                  <th>OI</th>
                  <th>Quadrant</th>
                </tr>
              </thead>
              <tbody>
                {breadth.rows.map((r) => (
                  <tr key={r.symbol}>
                    <td className="strong">{r.symbol}</td>
                    <td className="muted">{r.weight ? `${r.weight}%` : 'index'}</td>
                    <td className="muted">{pctText(r.price_pct)}</td>
                    <td className="muted">{pctText(r.oi_pct)}</td>
                    <td className={r.quadrant ? voteTone(r.score) : 'dim'}>{r.quadrant ? QUAD_LABEL[r.quadrant] : 'no data'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        ) : (
          <div className="muted">
            No heavyweight scan yet today. Scans run at 09:20, 10:15, 11:30, 13:30 and 14:45 IST on trading
            days, or use Scan now in the OI row.
          </div>
        )}
      </Panel>

      <div className="fine-print">
        This page shows the data and how each factor voted. It is information only, not advice, and it
        is not a prediction. Markets can move against any read, and trading carries risk of loss.
        Weights change with India VIX: below {VIX_LOW} is range, {VIX_LOW} to {VIX_HIGH} is balanced,
        above {VIX_HIGH} is trending. The PCR changes come from stored readings taken every 5 minutes during
        market hours, so they survive a page reload. Before the open, the previous close's levels are shown for
        reference and do not vote.
      </div>
    </div>
  );
}
