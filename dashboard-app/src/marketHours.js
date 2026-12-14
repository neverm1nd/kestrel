// NSE hours in IST, Monday to Friday, 09:15 to 15:30. Exchange holidays are not known here.
export function nseOpen(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata', weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(now);
  const get = (t) => parts.find((p) => p.type === t)?.value;
  if (get('weekday') === 'Sat' || get('weekday') === 'Sun') return false;
  const mins = Number(get('hour')) * 60 + Number(get('minute'));
  return mins >= 9 * 60 + 15 && mins < 15 * 60 + 30;
}

// A background scanner that is switched on but outside market hours is idle, not running.
export function runningLabel(running, open) {
  if (!running) return 'STOPPED';
  return open ? 'RUNNING' : 'IDLE (Market Closed)';
}
