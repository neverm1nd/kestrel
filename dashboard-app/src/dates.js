// Dates are shown as DD-Mon-YYYY across the dashboard (for example 17-Dec-2026).
// fmtDate rewrites the leading YYYY-MM-DD of a string and keeps anything after it
// (a time, for example), so no timezone shift can move the day.
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function fmtDate(v) {
  if (v === null || v === undefined || v === '') return '--';
  return String(v).replace(/^(\d{4})-(\d{2})-(\d{2})/, (_, y, m, d) => `${d}-${MONTHS[Number(m) - 1]}-${y}`);
}
