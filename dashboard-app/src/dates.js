// Dates are shown as DD-Mon-YYYY across the dashboard (for example 17-Dec-2026).
// fmtDate rewrites the leading YYYY-MM-DD of a string and keeps anything after it
// (a time, for example), so no timezone shift can move the day.
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function fmtDate(v) {
  if (v === null || v === undefined || v === '') return '--';
  // A date alone, or a date with a time: 2026-12-14T19:49 -> 14-Dec-2026 19:49, and
  // 2026-12-14 09:42:54+05:30 -> 14-Dec-2026 09:42 IST.
  return String(v).replace(
    /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?/,
    (_, y, m, d, hh, mm, tz) => {
      const day = `${d}-${MONTHS[Number(m) - 1]}-${y}`;
      if (!hh) return day;
      const ist = tz === '+05:30' || tz === '+0530';
      return `${day} ${hh}:${mm}${ist ? ' IST' : ''}`;
    },
  );
}
