// Number formatting shared by every screen.
// roundTo removes the sign from zero, so -0.001 shows as 0.00, never -0.00 or -0.
export const isNum = (n) => typeof n === 'number' && Number.isFinite(n);

export function roundTo(v, d = 2) {
  const f = 10 ** d;
  const r = Math.round(v * f) / f;
  return r === 0 ? 0 : r;
}

// Plain fixed decimals, no thousands separators: 1.5 -> "1.50". Missing values show "--".
export function fixed(v, d = 2) {
  return isNum(v) ? roundTo(v, d).toFixed(d) : '--';
}

// Thousands separators with fixed decimals. en-IN groups as 1,63,697 (lakh); en-US as 163,697.
export function grouped(v, d = 0, locale = 'en-IN') {
  return isNum(v)
    ? roundTo(v, d).toLocaleString(locale, { minimumFractionDigits: d, maximumFractionDigits: d })
    : '--';
}

// Signed value with a leading + for positives: +1.50, -0.25, 0.00.
export function signed(v, d = 2, suffix = '') {
  if (!isNum(v)) return '--';
  const r = roundTo(v, d);
  return (r > 0 ? '+' : '') + grouped(r, d) + suffix;
}

// Indian indices use lakh grouping; everything else uses Western grouping.
export function localeFor(country) {
  return country === 'IN' ? 'en-IN' : 'en-US';
}
