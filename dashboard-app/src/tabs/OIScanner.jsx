import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { nseOpen, runningLabel } from '../marketHours.js';
import { grouped, signed } from '../numfmt.js';
import { Panel, Btn, Badge, Empty, Select, toneOf } from '../components/ui.jsx';

const SIGNALS = [
  ['', 'All Signals'],
  ['long_buildup', 'Long Buildup Only'],
  ['short_buildup', 'Short Buildup Only'],
  ['short_covering', 'Short Covering'],
  ['long_unwinding', 'Long Unwinding'],
];
const STRENGTHS = [
  ['0', 'All Strengths'],
  ['1', 'Strength > 1'],
  ['2', 'Strength > 2'],
  ['5', 'Strength > 5'],
];
const SCHEDULE = '10:15 — 15:30 IST';

// An outlier needs a clear move in price AND in open interest. Small moves near zero
// flip the buildup/covering label, so they are hidden in the default view.
export const OUTLIER_PRICE_PCT = 1.0;
export const OUTLIER_OI_PCT = 5.0;
export const isOutlier = (r) =>
  Math.abs(r.price_change_pct || 0) >= OUTLIER_PRICE_PCT && Math.abs(r.oi_change_pct || 0) >= OUTLIER_OI_PCT;
const VIEWS = [
  ['outliers', `Outliers only (price ≥ ${OUTLIER_PRICE_PCT}%, OI ≥ ${OUTLIER_OI_PCT}%)`],
  ['all', 'All stocks'],
];

export default function OIScanner() {
  const { log } = useStore();
  const [signal, setSignal] = useState('');
  const [strength, setStrength] = useState('0');
  const [view, setView] = useState('outliers');
  const [summary, setSummary] = useState({});
  const [results, setResults] = useState([]);
  const [scanner, setScanner] = useState({ running: false });

  const loadResults = useCallback(async () => {
    try {
      const d = await api(`/api/scanner/oi/results?signal=${signal}&min_strength=${parseFloat(strength) || 0}`);
      setResults(d.results || []);
      setSummary(d.summary || {});
    } catch {
      // Keep the last results.
    }
  }, [signal, strength]);

  useEffect(() => {
    loadResults();
  }, [loadResults]);

  // Scanner status and totals, refreshed every minute as before.
  useEffect(() => {
    async function loadSummary() {
      try {
        const d = await api('/api/scanner/oi/summary');
        setScanner((s) => ({ ...s, running: !!d.scanner_running }));
        if (d.scanned > 0) {
          setSummary((s) => ({
            ...s,
            scanned: d.scanned,
            long_buildup: d.long_buildup || 0,
            short_buildup: d.short_buildup || 0,
          }));
        }
      } catch {
        // Keep the last value.
      }
    }
    loadSummary();
    const id = setInterval(loadSummary, 60000);
    return () => clearInterval(id);
  }, []);

  async function runScan() {
    log('Running OI scan on all F&O stocks...', 'info');
    try {
      const d = await api('/api/scanner/oi/scan', { method: 'POST' });
      log(`OI scan complete: ${d.total} stocks scanned`, 'success');
      loadResults();
    } catch (e) {
      log('OI scan failed: ' + e.message, 'error');
    }
  }

  async function startScanner() {
    try {
      const d = await api('/api/scanner/oi/start', { method: 'POST' });
      log('Hourly OI scanner started: ' + d.schedule, 'success');
      setScanner({ running: true });
    } catch (e) {
      log('Failed to start scanner: ' + e.message, 'error');
    }
  }

  async function stopScanner() {
    try {
      await api('/api/scanner/oi/stop', { method: 'POST' });
      log('OI scanner stopped', 'warn');
      setScanner({ running: false });
    } catch {
      // The console shows the error.
    }
  }

  const shown = view === 'outliers' ? results.filter(isOutlier) : results;
  const byName = (name) => shown.filter((r) => r.signal === name);
  const longs = byName('long_buildup');
  const shorts = byName('short_buildup');
  const sc = byName('short_covering');
  const lu = byName('long_unwinding');

  return (
    <div className="stack">
      <div className="metric-grid">
        <div className="metric">
          <div className="metric-label">Scanned</div>
          <div className="metric-value">{summary.scanned ?? '--'}</div>
          <div className="metric-sub">{summary.timestamp ? 'Last: ' + new Date(summary.timestamp).toLocaleTimeString('en-IN', { hour12: false }) : 'Not scanned yet'}</div>
        </div>
        <div className="metric">
          <div className="metric-label">Long Buildup</div>
          <div className="metric-value up">{summary.long_buildup ?? '--'}</div>
          <div className="metric-sub up">OI {'↑'} Price {'↑'}</div>
        </div>
        <div className="metric">
          <div className="metric-label">Short Buildup</div>
          <div className="metric-value down">{summary.short_buildup ?? '--'}</div>
          <div className="metric-sub down">OI {'↑'} Price {'↓'}</div>
        </div>
        <div className="metric">
          <div className="metric-label">Scanner</div>
          <div className={`metric-value small ${scanner.running && nseOpen() ? 'up' : 'muted'}`}>{runningLabel(scanner.running, nseOpen())}</div>
          <div className={`metric-sub ${scanner.running && nseOpen() ? 'up' : 'neutral'}`}>{scanner.running ? (nseOpen() ? SCHEDULE : 'Idle until 09:15 IST') : 'Stopped'}</div>
        </div>
      </div>

      <div className="toolbar wrap">
        <Btn tone="amber" onClick={runScan}>{'▶'} Run Scan Now</Btn>
        <Btn tone="green" onClick={startScanner}>{'↻'} Start Hourly</Btn>
        <Btn tone="red" onClick={stopScanner}>{'■'} Stop</Btn>
        <span className="grow" />
        <Select value={signal} onChange={setSignal} options={SIGNALS} className="input" />
        <Select value={view} onChange={setView} options={VIEWS} className="input" />
        <Select value={strength} onChange={setStrength} options={STRENGTHS} className="input small-input" />
      </div>

      <div className="grid-2">
        <SignalPanel title={'\u{1F7E2} Long Buildup — Go Long'} badge="green" rows={longs} />
        <SignalPanel title={'\u{1F534} Short Buildup — Go Short'} badge="red" rows={shorts} />
      </div>
      <div className="grid-2">
        <SignalPanel title={'\u{1F7E1} Short Covering — Weak Bullish'} badge="amber" rows={sc} short />
        <SignalPanel title={'\u{1F7E0} Long Unwinding — Weak Bearish'} badge="blue" rows={lu} short />
      </div>
    </div>
  );
}

function SignalPanel({ title, badge, rows, short }) {
  return (
    <Panel
      title={title}
      badge={<Badge tone={badge}>{rows.length}</Badge>}
      bodyClass={short ? 'scroll-box short' : 'scroll-box'}
    >
      {rows.length === 0 ? (
        <Empty>No stocks in this category</Empty>
      ) : (
        <table className="data-table">
          <thead>
            <tr>
              <th>Stock</th>
              <th className="num">LTP</th>
              <th className="num">Price %</th>
              <th className="num">OI Chg %</th>
              <th className="num">Volume</th>
              <th className="num">Strength</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.symbol}>
                <td className="cyan strong">{r.symbol}</td>
                <td className="num">{r.ltp ? grouped(Number(r.ltp), 2) : '--'}</td>
                <td className={`num ${toneOf(r.price_change_pct)}`}>
                  {signed(r.price_change_pct || 0, 2, '%')}
                </td>
                <td className={`num ${toneOf(r.oi_change_pct)}`}>
                  {signed(r.oi_change_pct || 0, 2, '%')}
                </td>
                <td className="num">{(r.volume || 0).toLocaleString('en-IN')}</td>
                <td className="num amber strong">{(r.signal_strength || 0).toFixed(1)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Panel>
  );
}
