// Dates are shown as mm/dd/yyyy across the dashboard.
// fmtDate rewrites the leading YYYY-MM-DD of a string and keeps anything after it
// (a time, for example), so no timezone shift can move the day.
export function fmtDate(v) {
  if (v === null || v === undefined || v === '') return '--';
  return String(v).replace(/^(\d{4})-(\d{2})-(\d{2})/, '$2/$3/$1');
}
