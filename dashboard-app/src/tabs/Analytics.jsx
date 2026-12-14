import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel, Metric, Empty, Select, money, toneOf } from '../components/ui.jsx';

const PERIODS = [
  ['monthly', 'Monthly'],
  ['weekly', 'Weekly'],
  ['daily', 'Daily'],
];

// Four columns for both rows, so Avg Loss stays beside Avg Win instead of wrapping onto its own line.
const PERF_ROW = { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 8 };

function EmotionEmpty({ note }) {
  return (
    <div style={{ padding: '12px 4px' }}>
      <div className="strong">No closed trades yet</div>
      <div className="muted tiny" style={{ marginTop: 4 }}>
        Emotion patterns appear once trades are exited. Record the emotion at entry on each trade.
        {note && note !== 'No closed trades to analyze' ? ` (${note})` : ''}
      </div>
    </div>
  );
}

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

  // Field names match PerformanceMetrics (core/models.py). Win rate is already in per cent.
  const winRate = perf?.win_rate_pct;
  const finite = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const slip = (v, n) => (n ? money(v || 0) : '--');
  // Emotions come back as {message} when there are no closed trades, so only real entries count.
  const emotionRows = emotions && !emotions.message ? Object.entries(emotions) : [];

  return (
    <div className="stack">
      <div className="metric-grid">
        <Metric label="Total Trades" value={perf?.total_trades ?? 0} />
        <Metric
          label="Win Rate"
          value={winRate != null ? winRate.toFixed(1) + '%' : '--'}
          valueTone={winRate >= 50 ? 'up' : winRate ? 'down' : ''}
        />
        <Metric label="Net P&L (after charges)" value={money(perf?.total_pnl || 0)} valueTone={toneOf(perf?.total_pnl)} />
        <Metric label="Expectancy / trade" value={money(perf?.expectancy || 0)} valueTone={toneOf(perf?.expectancy)} />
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
              <div className="metric-row" style={PERF_ROW}>
                <Metric label="Winners" value={perf.winning_trades || 0} valueTone="up" small />
                <Metric label="Losers" value={perf.losing_trades || 0} valueTone="down" small />
                <Metric label="Avg Win" value={money(perf.avg_win || 0)} valueTone="up" small />
                <Metric label="Avg Loss" value={money(perf.avg_loss || 0)} valueTone="down" small />
              </div>
              <div className="metric-row" style={PERF_ROW}>
                <Metric label="Profit Factor" value={finite(perf.profit_factor) != null ? perf.profit_factor.toFixed(2) : perf.winning_trades > 0 ? '∞' : '--'} small />
                <Metric label="Max Drawdown" value={money(perf.max_drawdown_inr || 0)} valueTone="down" small />
                <Metric label="Best Trade" value={money(perf.largest_win || 0)} valueTone="up" small />
                <Metric label="Worst Trade" value={money(perf.largest_loss || 0)} valueTone="down" small />
              </div>
              <div className="metric-row" style={PERF_ROW}>
                <Metric label="Max Streak" value={`${perf.max_win_streak || 0}W / ${perf.max_loss_streak || 0}L`} small />
                <Metric label="Est. Charges" value={money(perf.total_charges || 0)} small />
                <Metric label="Entry Slippage" value={money(perf.avg_entry_slippage_inr || 0)} small />
                <Metric label="Exit Slippage" value={slip(perf.avg_exit_slippage_inr, perf.measured_exit_trades)} small />
              </div>
            </>
          )}
        </Panel>

        <Panel title="Emotion Analysis">
          {emotionRows.length === 0 ? (
            <EmotionEmpty note={emotions?.message} />
          ) : (
            emotionRows.map(([emotion, s]) => (
              <div className="strategy-card static" key={emotion}>
                <div className="strategy-name">{emotion}</div>
                <div className="strategy-desc">
                  Trades: {s.count || 0} | Win Rate:{' '}
                  {typeof s.win_rate === 'number' ? s.win_rate.toFixed(0) + '%' : '--'} | Avg P&amp;L: {money(s.avg_pnl || 0)}
                </div>
              </div>
            ))
          )}
        </Panel>
      </div>
    </div>
  );
}
