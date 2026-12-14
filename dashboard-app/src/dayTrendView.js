// The regime read used by Trade screens: the last saved Day Trend view, with its bias, spread and tag
// computed from that same view. Reloads on mount, every 30 seconds, and whenever Sync all completes.
import { useEffect, useState } from 'react';
import { api } from './api.js';
import { useStore } from './store.jsx';
import { biasOf, regimeTag } from './tabs/DayTrend.jsx';
import { ivRv } from './levels.js';

export function useRegimeView() {
  const { syncVersion } = useStore();
  const [state, setState] = useState({ loaded: false, view: null, updated: null });

  useEffect(() => {
    let alive = true;
    const pull = () =>
      api('/api/day-trend')
        .then((r) => alive && setState({ loaded: true, view: r?.view || null, updated: r?.last_updated || null }))
        .catch(() => alive && setState((s) => ({ ...s, loaded: true })));
    pull();
    const id = setInterval(pull, 30000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [syncVersion]);

  const view = state.view;
  const bias = view ? biasOf(view.factors || []) : null;
  const score = typeof bias?.score === 'number' ? bias.score : null;
  const iv = ivRv(view?.vol?.iv, view?.vol?.rv30);
  const tag = regimeTag(score, iv.spread);
  const ageMin = state.updated ? Math.round((Date.now() - new Date(state.updated).getTime()) / 60000) : null;
  return { loaded: state.loaded, view, bias, score, iv, tag, ageMin, updated: state.updated };
}
