import { useEffect, useState } from 'react';
import { useStore } from '../store.jsx';
import { fmtDate } from '../dates.js';

function clockParts(now) {
  return {
    time: now.toLocaleTimeString('en-IN', { hour12: false, timeZone: 'Asia/Kolkata' }),
    date: `${now.toLocaleDateString('en-US', { weekday: 'short', timeZone: 'Asia/Kolkata' })}, ${fmtDate(
      now.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' }),
    )}`,
  };
}

export default function Topbar({ onMenu }) {
  const { kite, syncAll } = useStore();
  const [now, setNow] = useState(() => new Date());
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState('');

  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);

  const clock = clockParts(now);

  let kiteDot = 'warning';
  let kiteText = 'Checking...';
  if (kite.apiOnline === false) {
    kiteDot = 'offline';
    kiteText = 'Kite: --';
  } else if (kite.authenticated) {
    kiteDot = 'online';
    kiteText = 'Kite: ' + kite.userName;
  } else if (kite.available) {
    kiteDot = 'warning';
    kiteText = 'Kite: Not logged in';
  } else if (kite.apiOnline) {
    kiteDot = 'offline';
    kiteText = 'Kite: Unavailable';
  }

  async function onSync() {
    setSyncing(true);
    setSyncMsg('Syncing...');
    const r = await syncAll();
    setSyncMsg(r.summary);
    setSyncing(false);
  }

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button type="button" className="menu-btn" onClick={onMenu} aria-label="Open screen menu">
          ☰ Menu
        </button>
        <div className="brand-block">
          <div className="brand-name">KESTREL</div>
          <div className="brand-tag">Systematic Trading Desk</div>
        </div>
        <div className="topbar-status">
          <span className={`status-dot ${kiteDot}`} />
          <span>{kiteText}</span>
        </div>
        <div className="topbar-status">
          <span
            className={`status-dot ${kite.apiOnline ? 'online' : kite.apiOnline === false ? 'offline' : 'warning'}`}
          />
          <span>{kite.apiOnline ? 'API Online' : kite.apiOnline === false ? 'API Offline' : 'API'}</span>
        </div>
      </div>
      <div className="topbar-right">
        <button type="button" className="sync-btn" onClick={onSync} disabled={syncing}>
          Sync all
        </button>
        <span className="sync-status">{syncMsg}</span>
        <span className="topbar-date">{clock.date}</span>
        <span className="topbar-clock">{clock.time}</span>
      </div>
    </header>
  );
}
