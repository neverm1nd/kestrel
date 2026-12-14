import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { api, setErrorSink, setOutageSink } from './api.js';

const StoreContext = createContext(null);

const KITE_POLL_MS = 30000;
const HEALTH_POLL_MS = 15000;

function stamp() {
  return new Date().toLocaleTimeString('en-IN', { hour12: false });
}

export function StoreProvider({ children }) {
  const [logs, setLogs] = useState([
    { id: 0, ts: stamp(), level: 'info', msg: 'Kestrel Terminal initialized' },
  ]);
  const [kite, setKite] = useState({ apiOnline: null, available: false, authenticated: false, userName: '' });
  const [health, setHealth] = useState(null); // { status, since, login }
  const [syncVersion, setSyncVersion] = useState(0); // bumps after each successful sync
  const lastErr = useRef(null);
  const seq = useRef(1);

  const log = useCallback((msg, level = 'info') => {
    setLogs((prev) => [...prev.slice(-199), { id: seq.current++, ts: stamp(), level, msg }]);
  }, []);

  // Errors from api() go to the console, once per message for outages.
  useEffect(() => {
    setErrorSink((msg, level, outage) => {
      if (outage) {
        if (lastErr.current === msg) return;
        lastErr.current = msg;
      } else {
        lastErr.current = null;
      }
      log(msg, level);
    });
    setOutageSink((down) => {
      if (!down && lastErr.current) {
        lastErr.current = null;
      }
    });
  }, [log]);

  const refreshKite = useCallback(async () => {
    try {
      const d = await api('/api/kite/status');
      setKite({
        apiOnline: true,
        available: !!d.available,
        authenticated: !!d.authenticated,
        userName: d.user_name || d.user_id || '',
      });
    } catch {
      setKite((k) => ({ ...k, apiOnline: false }));
    }
  }, []);

  const refreshHealth = useCallback(async () => {
    try {
      setHealth(await api('/api/live/health'));
    } catch {
      // Server unreachable: the console already says so.
    }
  }, []);

  useEffect(() => {
    refreshKite();
    refreshHealth();
    const a = setInterval(refreshKite, KITE_POLL_MS);
    const b = setInterval(refreshHealth, HEALTH_POLL_MS);
    return () => {
      clearInterval(a);
      clearInterval(b);
    };
  }, [refreshKite, refreshHealth]);

  // Sync all: FII/DII cash and F&O positions. Runs from the top bar and after
  // each Kite login, so a laptop that was off catches up. Returns a summary line.
  const syncAll = useCallback(async () => {
    try {
      const d = await api('/api/fii-dii/sync', { method: 'POST' });
      const s = d.sync;
      const cashText = s.cash && s.cash.fetched.length ? `cash ${s.cash.fetched.join(', ')}` : 'cash: nothing new';
      // Kite: close out Kestrel trades and record today's manual trades (core/manual_journal.py).
      let journalText = '';
      try {
        const j = await api('/api/journal/sync-kite', { method: 'POST' });
        journalText = j.error
          ? ' · journal: ' + j.error
          : ` · journal: ${j.manual.length} manual trade(s), ${j.closed} Kestrel trade(s) closed`;
      } catch (e) {
        journalText = ' · journal sync failed';
        log('Journal sync: ' + e.message, 'warn');
      }
      const summary = `${cashText} · F&O ${s.fo_fetched.length} day(s)${journalText}`;
      log('Sync complete: ' + summary, s.errors.length ? 'warn' : 'success');
      s.errors.forEach((e) => log('Sync: ' + e, 'warn'));
      setSyncVersion((v) => v + 1);
      return { ok: true, summary: summary + (s.errors.length ? ` · ${s.errors.length} error(s)` : '') };
    } catch (e) {
      log('Sync failed: ' + e.message, 'error');
      return { ok: false, summary: 'Sync failed' };
    }
  }, [log]);

  // Live ticks: one websocket to the server. Each tab registers the tokens it
  // shows (per group) and subscribes to tick batches.
  const [liveStatus, setLiveStatus] = useState('offline'); // live | connecting | offline
  const liveSets = useRef({});
  const wsRef = useRef(null);
  const tickListeners = useRef(new Set());

  const sendTokens = useCallback(() => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== 1) return;
    const all = new Set();
    Object.values(liveSets.current).forEach((set) => set.forEach((t) => all.add(t)));
    ws.send(JSON.stringify({ tokens: [...all] }));
  }, []);

  const setLiveGroup = useCallback(
    (group, list) => {
      liveSets.current[group] = new Set((list || []).filter((t) => t != null).map(Number));
      sendTokens();
    },
    [sendTokens]
  );

  const subscribeTicks = useCallback((fn) => {
    tickListeners.current.add(fn);
    return () => tickListeners.current.delete(fn);
  }, []);

  useEffect(() => {
    let closed = false;
    let retry = null;
    function connect() {
      if (closed) return;
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      let ws;
      try {
        ws = new WebSocket(`${proto}//${window.location.host}/ws/ticks`);
      } catch {
        retry = setTimeout(connect, 5000);
        return;
      }
      wsRef.current = ws;
      ws.onopen = () => {
        setLiveStatus('connecting');
        sendTokens();
      };
      ws.onmessage = (ev) => {
        let m;
        try {
          m = JSON.parse(ev.data);
        } catch {
          return;
        }
        setLiveStatus(m.status || 'connecting');
        if (m.ticks) tickListeners.current.forEach((fn) => fn(m.ticks));
      };
      ws.onclose = () => {
        setLiveStatus('offline');
        if (!closed) retry = setTimeout(connect, 3000);
      };
      ws.onerror = () => {};
    }
    connect();
    return () => {
      closed = true;
      clearTimeout(retry);
      if (wsRef.current) wsRef.current.close();
    };
  }, [sendTokens]);

  const value = useMemo(
    () => ({
      logs, log, kite, refreshKite, health, refreshHealth, syncAll, syncVersion,
      liveStatus, setLiveGroup, subscribeTicks,
    }),
    [logs, log, kite, refreshKite, health, refreshHealth, syncAll, syncVersion,
      liveStatus, setLiveGroup, subscribeTicks]
  );
  return <StoreContext.Provider value={value}>{children}</StoreContext.Provider>;
}

export function useStore() {
  const ctx = useContext(StoreContext);
  if (!ctx) throw new Error('useStore must be used inside StoreProvider');
  return ctx;
}
