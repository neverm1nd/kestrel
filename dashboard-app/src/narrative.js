// The plain-English "What this means today" view. A pure function of the Day Trend view (the same object the
// Day Trend screen draws), so the Dashboard and Day Trend always say the same thing about the same numbers.
import { biasOf, regimeTag, LEAN } from './bias.js';
import { maxPainSource, isNum } from './levels.js';

const r0 = (x) => Math.round(x).toLocaleString('en-IN');

// Indicative conviction tier, mirroring scanner/risk_scaling.py. VWAP alignment is not in the view, so the
// tier shown here ignores it. The Trade Desk applies the real check to each trade.
const TIER_PCT = { LOW: 0.4, STANDARD: 1.0, HIGH: 1.5 };
function indicativeTier(absBias, dte, ivrv, aligned) {
  const haveIv = isNum(ivrv) && isNum(dte);
  if (haveIv && absBias >= 0.55 && aligned >= 5 && dte >= 3 && ivrv >= 2.0) return 'HIGH';
  if (haveIv && absBias >= 0.35 && absBias < 0.55 && dte >= 2 && ivrv >= 1.0) return 'STANDARD';
  return 'LOW';
}

function directionSection(factors, bias) {
  if (bias.score === null) return { key: 'direction', title: 'Direction and why', lines: ['No bias reading yet. The factors have not loaded.'] };
  const sign = bias.score >= 0 ? 1 : -1;
  const contrib = factors
    .filter((f) => f.vote !== null && f.vote !== undefined && f.weight > 0)
    .map((f) => ({ name: f.name, c: f.weight * f.vote * sign }));
  const driving = contrib.filter((x) => x.c > 0).sort((a, b) => b.c - a.c).slice(0, 2).map((x) => x.name);
  const opposing = contrib.filter((x) => x.c < 0).sort((a, b) => a.c - b.c).slice(0, 2).map((x) => x.name);
  const word = bias.label === 'MIXED / NEUTRAL' ? 'no clear lean' : bias.label.toLowerCase();
  return {
    key: 'direction',
    title: 'Direction and why',
    lines: [
      `The market shows ${word} (score ${bias.score.toFixed(2)}; ${bias.used} of ${factors.length} factors read).`,
      `Pulling it up: ${driving.join(', ') || 'nothing clear'}. Pulling it down: ${opposing.join(', ') || 'nothing clear'}.`,
    ],
  };
}

function strategySection(bias, spread) {
  const tag = regimeTag(bias.score, spread);
  const lines = [];
  if (!tag) {
    lines.push('No strategy yet: the bias or the option-pricing read is still missing.');
  } else if (tag.label === 'NO-TRADE / CHOP') {
    lines.push('No trade. The bias is too weak to commit to a direction, and option prices are not rich enough to sell. Wait for the factors to line up.');
  } else if (tag.label === 'SELL PREMIUM') {
    lines.push(`Options look expensive (implied volatility is ${spread.toFixed(1)} points above realised) and there is no clear direction. An iron condor or strangle fits.`);
  } else if (tag.label === 'CREDIT SPREADS') {
    lines.push(`Options look expensive (implied volatility is ${spread.toFixed(1)} points above realised). Sell a credit spread on the side the bias is against.`);
  } else if (tag.label === 'DEBIT / DIRECTIONAL') {
    lines.push(`Options look cheap (implied volatility is ${Math.abs(spread).toFixed(1)} points at or below realised). Buy a debit spread in the bias direction (Bull Call or Bear Put).`);
  } else {
    lines.push('Between the rules: no clear strategy. Wait for the reading to settle.');
  }
  return { key: 'strategy', title: 'Strategy and why', lines };
}

function levelsSection(view, dte) {
  const vol = view.vol || {};
  const st = vol.straddle || {};
  const live = view.live || {};
  const prev = view.prevClose || {};
  const lines = [];
  if (isNum(st.lower) && isNum(st.upper)) {
    lines.push(`Expected one-standard-deviation range for the session: ${r0(st.lower)} to ${r0(st.upper)}. Most closes should land inside it.`);
  } else {
    lines.push('Expected range not available yet (it is captured at 09:20 or on Sync all).');
  }
  const mp = maxPainSource(live, st, prev);
  if (mp) lines.push(`Max pain ${r0(mp.value)} (${mp.label}). Price often drifts toward it into expiry, so treat it as a magnet, not a target.`);
  const call = [live.call_wall, st.call_wall, prev.call_wall].find(isNum);
  const put = [live.put_wall, st.put_wall, prev.put_wall].find(isNum);
  if (isNum(call) || isNum(put)) {
    lines.push(`${isNum(call) ? `Call wall ${r0(call)} is resistance` : 'No call wall'}; ${isNum(put) ? `put wall ${r0(put)} is support` : 'no put wall'}.`);
  }
  if (dte === 0) lines.push('Expiry day: gamma is at its highest, so option prices move fast near the strikes. Expect sharp swings and size down.');
  return { key: 'levels', title: 'Key levels and expiry', lines };
}

function postureSection(bias, factors, dte, spread, canTrade) {
  const sign = bias.score === null ? 0 : bias.score >= 0 ? 1 : -1;
  const aligned = factors.filter((f) => f.vote !== null && f.vote !== undefined && sign !== 0 && Math.sign(f.vote) === sign).length;
  const tier = bias.score === null ? null : indicativeTier(Math.abs(bias.score), dte, spread, aligned);
  const lines = [];
  if (tier) lines.push(`Likely conviction tier: ${tier} (${TIER_PCT[tier].toFixed(2)}% of capital per trade). The Trade Desk sets the final tier for each trade and also checks VWAP.`);
  else lines.push('Conviction tier: not set until the bias reads.');
  if (canTrade === true) lines.push('Entries: open. The risk gate allows new trades.');
  else if (canTrade === false) lines.push('Entries: locked. The risk gate is blocking new trades.');
  else lines.push('Entries: check the risk gate on the Command Center.');
  return { key: 'posture', title: 'Sizing and risk posture', lines };
}

// The headline: direction plus the strategy in a few words.
function headlineOf(bias, spread) {
  const tag = regimeTag(bias.score, spread);
  if (bias.score === null) return 'Waiting for the market read';
  const direction = bias.label === 'MIXED / NEUTRAL' ? 'No clear direction' : bias.label.replace(' LEAN', ' lean').toLowerCase().replace(/^./, (c) => c.toUpperCase());
  return tag ? `${direction} · ${tag.label.toLowerCase()}` : direction;
}

export function plainEnglish(view, canTrade = null) {
  const factors = view?.factors || [];
  const bias = biasOf(factors);
  const vol = view?.vol || {};
  const spread = isNum(vol.iv_rv_spread) ? vol.iv_rv_spread : null;
  const niftyExp = (view?.expiry?.expiries || []).find((e) => e.underlying === 'NIFTY');
  const dte = isNum(niftyExp?.dte) ? niftyExp.dte : null;
  const tone = bias.tone || 'neutral';
  return {
    headline: headlineOf(bias, spread),
    tone,
    sections: [
      directionSection(factors, bias),
      strategySection(bias, spread),
      levelsSection(view || {}, dte),
      postureSection(bias, factors, dte, spread, canTrade),
    ],
  };
}

export { LEAN };
