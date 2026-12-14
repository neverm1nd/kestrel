// One definition for each derived number, used on Dashboard, Day Trend and Proposals.

export const isNum = (x) => typeof x === 'number' && Number.isFinite(x);

export const pctText = (x) => (isNum(x) ? (x > 0 ? '+' : '') + x.toFixed(2) + '%' : '--');

// Spot vs max pain, in percent: (spot - max pain) / max pain. Both inputs must come from the same chain reading.
export function spotVsMaxPain(spot, maxPain) {
  if (!isNum(spot) || !isNum(maxPain) || maxPain <= 0) return null;
  return ((spot - maxPain) / maxPain) * 100;
}

// IV - RV is computed from the two numbers shown beside it, so the difference always matches the display.
export function ivRv(iv, rv) {
  const ivN = isNum(iv) ? iv : null;
  const rvN = isNum(rv) ? rv : null;
  return {
    iv: ivN,
    rv: rvN,
    spread: ivN === null || rvN === null ? null : Math.round((ivN - rvN) * 100) / 100,
  };
}
