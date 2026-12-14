import { nseOpen } from './marketHours.js';
import { useEffect, useRef, useState } from 'react';
import { useStore } from './store.jsx';

// Live ticks for the tokens a tab shows. Returns the latest tick per token:
// { ltp, oi, close }. Tokens are registered per group, and cleared on unmount.
export function useLiveTicks(group, tokens) {
  const { setLiveGroup, subscribeTicks } = useStore();
  const [ticks, setTicks] = useState({});
  const wanted = useRef(new Set());
  const key = (tokens || []).filter((t) => t != null).join(',');

  useEffect(() => {
    const list = key ? key.split(',').map(Number) : [];
    wanted.current = new Set(list);
    setLiveGroup(group, list);
  }, [group, key, setLiveGroup]);

  useEffect(() => {
    const unsubscribe = subscribeTicks((batch) => {
      setTicks((prev) => {
        let changed = false;
        const next = { ...prev };
        for (const [tok, t] of Object.entries(batch)) {
          if (wanted.current.has(Number(tok))) {
            next[tok] = t;
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    });
    return () => {
      unsubscribe();
      setLiveGroup(group, []); // stop streaming this group's tokens
    };
  }, [group, setLiveGroup, subscribeTicks]);

  return ticks;
}

// Status badge for the live stream, shown on tabs that use it.
export function LiveBadge() {
  const { liveStatus } = useStore();
  const map = {
    live: nseOpen() ? ['● LIVE · streaming', 'live'] : ['CLOSED · last tick', 'dim'],
    connecting: ['connecting…', 'amber'],
    offline: ['offline · polling every 10–30s', 'dim'],
  };
  const [text, tone] = map[liveStatus] || map.connecting;
  return <span className={`live-badge ${tone}`}>{text}</span>;
}
