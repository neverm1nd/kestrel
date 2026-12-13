import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel, Metric, Empty, Select, money, toneOf } from '../components/ui.jsx';

const PERIODS = [
  ['monthly', 'Monthly'],
  ['weekly', 'Weekly'],
  ['daily', 'Daily'],
];

export default function Analytics() {
  const [period, setPeriod] = useState('monthly');
  const [perf, setPerf] = useState(null);
  const [emotions, setEmotions] = useState(null);

  const loadPerformance = useCallback(async () => {
    try {
      setPerf(await api('/api/analytics/performance?period=' + period));
    } catch {
      // The console shows the error.
    }
  }, [period]);

  const loadEmotions = useCallback(async () => {
    try {
      setEmotions(await api('/api/analytics/emotions'));
    } catch {
      // The console shows the error.
    }
  }, []);

  useEffect(() => {
    loadPerformance();
  }, [loadPerformance]);

  useEffect(() => {
    loadEmotions();
  }, [loadEmotions]);

  const winRate = perf?.win_rate;

  return (
    <div className="stack">
      <div className="metric-grid">
        <Metric label="Total Trades" value={perf?.total_trades ?? 0} />
        <Metric
          label="Win Rate"
          value={winRate != null ? (winRate * 100).toFixed(1) + '%' : '--'}
          valueTone={winRate >= 0.5 ? 'up' : winRate ? 'down' : ''}
        />
        <Metric label="Total P&L" value={money(perf?.total_pnl || 0)} valueTone={toneOf(perf?.total_pnl)} />
        <Metric label="Avg per Trade" value={money(perf?.avg_pnl || 0)} valueTone={toneOf(perf?.avg_pnl)} />
      </div>

      <div className="grid-2">
        <Panel
          title="Performance"
          actions={<Select value={period} onChange={setPeriod} options={PERIODS} className="input small-input" />}
        >
          {!perf ? (
            <Empty>No performance data yet</Empty>
          ) : (
            <>
              <div className="metric-row">
                <Metric label="Winners" value={perf.winners || 0} valueTone="up" small />
                <Metric label="Losers" value={perf.losers || 0} valueTone="down" small />
                <Metric label="Avg Win" value={money(perf.avg_win || 0)} valueTone="up" small />
                <Metric label="Avg Loss" value={money(perf.avg_loss || 0)} valueTone="down" small />
              </div>
              <div className="metric-row">
                <Metric label="Best Trade" value={money(perf.best_trade || 0)} valueTone="up" small />
                <Metric label="Worst Trade" value={money(perf.worst_trade || 0)} valueTone="down" small />
                <Metric label="Max Streak" value={`${perf.max_win_streak || 0}W / ${perf.max_loss_streak || 0}L`} small />
              </div>
            </>
          )}
        </Panel>

        <Panel title="Emotion Analysis">
          {!emotions || Object.keys(emotions).length === 0 ? (
            <Empty>Trade with emotion tracking to see patterns</Empty>
          ) : (
            Object.entries(emotions).map(([emotion, s]) => (
              <div className="strategy-card static" key={emotion}>
                <div className="strategy-name">{emotion}</div>
                <div className="strategy-desc">
                  Trades: {s.count || 0} | Win Rate:{' '}
                  {s.win_rate ? (s.win_rate * 100).toFixed(0) + '%' : '--'} | Avg P&amp;L: {money(s.avg_pnl || 0)}
                </div>
              </div>
            ))
          )}
        </Panel>
      </div>
    </div>
  );
}
