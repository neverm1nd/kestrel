// Money and sign formatting, same rules as the old dashboard.
export function formatINR(val) {
  if (val == null || isNaN(val)) return '₹0';
  const sign = val < 0 ? '-' : val > 0 ? '+' : '';
  const formatted = Math.abs(val).toLocaleString('en-IN', { maximumFractionDigits: 0 });
  return sign + '₹' + formatted;
}

export function pnlClass(val) {
  if (val > 0) return 'up';
  if (val < 0) return 'down';
  return 'neutral';
}
