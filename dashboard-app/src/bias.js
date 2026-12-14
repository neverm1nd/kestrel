// The composite Day Trend bias: the weighted average of the factor votes. Shared by Day Trend, the Dashboard
// and the plain-English view, so they all read the same score.
export const TAG_BAND = 0.25; // |bias| at or above this is a directional call
export const SPREAD_SELL = 1.5; // IV - RV must exceed this to sell premium with no bias
export const LEAN = 0.25; // weighted average needed to call a lean either way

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

// Strategy regime from the bias score and IV minus RV (vol points). Gaps have no tag.
export function regimeTag(score, spread) {
  if (score === null || spread === null) return null;
  const a = Math.abs(score);
  if (a < LEAN && spread > SPREAD_SELL) return { label: 'SELL PREMIUM', note: 'Iron condor or strangle', tone: 'up' };
  if (a >= LEAN && spread > 0) return { label: 'CREDIT SPREADS', note: 'Sell the side the bias is against', tone: 'up' };
  if (a >= TAG_BAND && spread <= 0) return { label: 'DEBIT / DIRECTIONAL', note: 'Options are cheap, buy the bias', tone: 'down' };
  if (a < LEAN && spread <= 0) return { label: 'NO-TRADE / CHOP', note: 'No edge from premium or direction', tone: 'down' };
  return { label: 'NO CLEAR TAG', note: 'Between the rules', tone: 'neutral' };
}
