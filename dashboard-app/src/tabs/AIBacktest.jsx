import { useEffect, useRef, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Btn, Panel, toneOf } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

const SIG_LABEL = {
  long_buildup: 'Long Buildup',
  short_buildup: 'Short Buildup',
  short_covering: 'Short Covering',
  long_unwinding: 'Long Unwinding',
};
const SIG_SHORT = { long_buildup: 'LB', short_buildup: 'SB', short_covering: 'SC', long_unwinding: 'LU' };
const SIG_TONE = {
  long_buildup: 'up',
  short_buildup: 'down',
  short_covering: 'cyan',
  long_unwinding: 'purple',
};
const SIGNALS = ['long_buildup', 'short_buildup', 'short_covering', 'long_unwinding'];
const WELCOME = (
  <>
    Ask me to backtest any OI strategy in plain English. Examples:
    <br />
    <span className="cyan mono">• "Backtest short covering signals from Nov 10 to Nov 14"</span>
    <br />
    <span className="cyan mono">• "Test long buildup signals on Nov 17, trade on Nov 18"</span>
    <br />
    <span className="cyan mono">• "Run a week-long backtest for Nov 3-7 and show me the win rates"</span>
    <br />
    <span className="cyan mono">• "Which signal type performed best last week?"</span>
  </>
);

// Chat answers use a small subset of markdown: bold, headers, bullets, code.
function Formatted({ text }) {
  const lines = String(text || '').split('\n');
  return (
    <div className="ai-text">
      {lines.map((line, i) => {
        if (/^### /.test(line)) return <div key={i} className="ai-h3">{line.slice(4)}</div>;
        if (/^## /.test(line)) return <div key={i} className="ai-h2">{line.slice(3)}</div>;
        const bullet = line.match(/^[•-] (.+)$/);
        const body = bullet ? bullet[1] : line;
        return (
          <div key={i} className={bullet ? 'ai-bullet' : ''}>
            {bullet && <span className="ai-bullet-mark">▸</span>}
            {inline(body)}
          </div>
        );
      })}
    </div>
  );
}

function inline(s) {
  // Split on **bold** and `code` markers, keeping the markers out of the text.
  const parts = String(s).split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((p, i) => {
    if (/^\*\*[^*]+\*\*$/.test(p)) return <strong key={i}>{p.slice(2, -2)}</strong>;
    if (/^`[^`]+`$/.test(p)) return <code key={i}>{p.slice(1, -1)}</code>;
    return <span key={i}>{p}</span>;
  });
}

// The last five weekdays up to today, in IST, as YYYY-MM-DD. Exchange holidays are not known here.
function lastFiveWeekdays() {
  const today = new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Kolkata' }));
  const pad = (n) => String(n).padStart(2, '0');
  const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const days = [];
  const d = new Date(today);
  while (days.length < 5) {
    if (d.getDay() !== 0 && d.getDay() !== 6) days.unshift(iso(d));
    d.setDate(d.getDate() - 1);
  }
  return [days[0], days[days.length - 1]];
}

export default function AIBacktest() {
  const { log } = useStore();
  const [status, setStatus] = useState({ tone: 'dim', text: 'Checking...' });
  const [messages, setMessages] = useState([{ id: 0, role: 'system', body: WELCOME }]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [charts, setCharts] = useState([]);
  const [sessionId, setSessionId] = useState(() => 'sess_' + Date.now());
  const [spikeRange] = useState(lastFiveWeekdays);
  const [spikeStart, setSpikeStart] = useState(spikeRange[0]);
  const [spikeEnd, setSpikeEnd] = useState(spikeRange[1]);
  const [spikeBusy, setSpikeBusy] = useState(false);
  const [spikeStatus, setSpikeStatus] = useState('');
  const seq = useRef(1);
  const chatRef = useRef(null);

  useEffect(() => {
    async function check() {
      try {
        const d = await api('/api/ai/status');
        if (d.ready) setStatus({ tone: 'green', text: 'Ready — Claude Sonnet connected' });
        else if (d.available && !d.kite_connected) setStatus({ tone: 'amber', text: 'Connect to Kite first' });
        else setStatus({ tone: 'red', text: 'API key not configured' });
      } catch {
        // Keep the last status.
      }
    }
    check();
    const id = setInterval(check, 30000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const el = chatRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  function push(role, body, extra = {}) {
    const id = seq.current++;
    setMessages((m) => [...m, { id, role, body, ...extra }]);
    return id;
  }

  async function send() {
    const msg = input.trim();
    if (!msg || busy) return;
    setInput('');
    setBusy(true);
    push('user', msg);
    const thinkingId = push('thinking', null);
    try {
      const d = await api('/api/ai/chat', { method: 'POST', body: { message: msg, session_id: sessionId } });
      setMessages((m) => m.filter((x) => x.id !== thinkingId));
      push('assistant', d.response);
      if (d.chart_data?.charts) setCharts(d.chart_data.charts);
      log('AI backtest complete', 'success');
    } catch (e) {
      setMessages((m) => m.filter((x) => x.id !== thinkingId));
      push('assistant', 'Error: ' + e.message + '. Make sure Kite is connected first.');
      log('AI error: ' + e.message, 'error');
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    try {
      await api('/api/ai/reset?session_id=' + sessionId, { method: 'POST' });
    } catch {
      // Clear locally even if the server call fails.
    }
    setSessionId('sess_' + Date.now());
    setMessages([{ id: seq.current++, role: 'system', body: 'Chat cleared. Ask me anything about OI backtesting.' }]);
    setCharts([]);
  }

  async function runSpike() {
    if (!spikeStart || !spikeEnd) {
      setSpikeStatus('Pick both dates');
      return;
    }
    setSpikeBusy(true);
    setSpikeStatus('Scanning all F&O stocks on 30-min bars... 1-3 min');
    try {
      const d = await api(`/api/scanner/oi/spikes?start=${spikeStart}&end=${spikeEnd}`);
      setCharts([d]);
      setSpikeStatus(`Done: ${d.spike_count} spikes`);
      log(`OI spike scan ${spikeStart} to ${spikeEnd}: ${d.spike_count} spikes`, 'success');
    } catch (e) {
      setSpikeStatus('Failed: ' + e.message);
      log('OI spike scan failed: ' + e.message, 'error');
    } finally {
      setSpikeBusy(false);
    }
  }

  return (
    <div className="ai-page">
      <div className="ai-status">
        <span className="caps amber">AI Assistant</span>
        <span className={`status-dot ${status.tone}`} />
        <span className={`tiny ${status.tone === 'green' ? 'green-text' : status.tone === 'amber' ? 'amber' : status.tone === 'red' ? 'red-text' : 'muted'}`}>
          {status.text}
        </span>
        <span className="grow" />
        <button type="button" className="btn small" onClick={reset}>Clear</button>
      </div>

      <div className="ai-chat" ref={chatRef}>
        {messages.map((m) => (
          <ChatMessage key={m.id} m={m} />
        ))}
      </div>

      <div className="spike-bar">
        <span className="caps amber">OI Spike Scan</span>
        <span>From</span>
        <input type="date" lang="en-US" className="input date-input" value={spikeStart} onChange={(e) => setSpikeStart(e.target.value)} />
        <span>To</span>
        <input type="date" lang="en-US" className="input date-input" value={spikeEnd} onChange={(e) => setSpikeEnd(e.target.value)} />
        <Btn tone="amber" small onClick={runSpike} disabled={spikeBusy}>Run</Btn>
        <span className="muted tiny">{spikeStatus}</span>
      </div>

      {charts.length > 0 && (
        <div className="chart-area">
          {charts.map((c, i) => (
            <Chart key={i} chart={c} />
          ))}
        </div>
      )}

      <div className="ai-input-row">
        <input
          type="text"
          className="input grow"
          placeholder="Ask me to backtest a strategy..."
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') send();
          }}
        />
        <button type="button" className="btn primary" onClick={send} disabled={busy}>
          {busy ? '...' : 'Send'}
        </button>
      </div>
    </div>
  );
}

function ChatMessage({ m }) {
  if (m.role === 'system') {
    return (
      <div className="ai-msg system">
        <div className="ai-label amber">SYSTEM</div>
        <div className="ai-body">{m.body}</div>
      </div>
    );
  }
  if (m.role === 'user') {
    return (
      <div className="ai-msg user">
        <div className="ai-label cyan">You</div>
        <div className="ai-user-text">{m.body}</div>
      </div>
    );
  }
  if (m.role === 'thinking') {
    return (
      <div className="ai-msg">
        <div className="ai-label amber">Claude</div>
        <div className="muted italic">Analyzing...</div>
      </div>
    );
  }
  return (
    <div className="ai-msg">
      <div className="ai-label amber">Claude</div>
      <Formatted text={m.body} />
    </div>
  );
}

function Chart({ chart }) {
  if (chart.type === 'single_day') return <SingleDay c={chart} />;
  if (chart.type === 'multi_day') return <MultiDay c={chart} />;
  if (chart.type === 'spike_scan') return <SpikeScan c={chart} />;
  return null;
}

function SingleDay({ c }) {
  return (
    <Panel title={`Backtest: ${fmtDate(c.signal_date)} → ${fmtDate(c.trade_date)} (${c.total_stocks} stocks)`}>
      {c.win_rates?.length > 0 && (
        <div className="signal-cards">
          {c.win_rates.map((wr) => (
            <div className="mini-card" key={wr.signal}>
              <div className={`caps ${SIG_TONE[wr.signal] || ''}`}>{SIG_LABEL[wr.signal] || wr.signal}</div>
              <div className="big-number">
                {wr.win_rate}% <span className="muted tiny">win rate</span> <span className="muted tiny">({wr.count} stocks)</span>
              </div>
              <div className={toneOf(wr.avg_pnl)}>Avg P&amp;L: {wr.avg_pnl >= 0 ? '+' : ''}{wr.avg_pnl}%</div>
              <div className="bar">
                <div style={{ width: `${Math.min(wr.win_rate, 100)}%`, background: 'currentColor' }} />
              </div>
            </div>
          ))}
        </div>
      )}
      {c.top_movers?.length > 0 && (
        <>
          <div className="caps muted">Top Movers</div>
          <table className="data-table">
            <thead>
              <tr>
                <th>Symbol</th>
                <th>Signal</th>
                <th className="num">P&amp;L</th>
                <th className="num">OI Chg</th>
              </tr>
            </thead>
            <tbody>
              {c.top_movers.map((m, i) => (
                <tr key={i}>
                  <td>{m.symbol}</td>
                  <td className="muted">{SIG_SHORT[m.signal] || m.signal}</td>
                  <td className={`num ${toneOf(m.pnl)}`}>{m.pnl >= 0 ? '+' : ''}{m.pnl}%</td>
                  <td className="num muted">{m.oi_change > 0 ? '+' : ''}{m.oi_change.toFixed(1)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </Panel>
  );
}

function MultiDay({ c }) {
  return (
    <Panel title={`Multi-Day Backtest: ${c.date_range} (${c.days_tested} days)`}>
      <div className="signal-cards">
        {SIGNALS.map((sig) => {
          const s = c.signals?.[sig];
          if (!s || s.total_trades === 0) return null;
          return (
            <div className="mini-card" key={sig}>
              <div className={`caps ${SIG_TONE[sig]}`}>{SIG_LABEL[sig]}</div>
              <div className="big-number">{s.win_rate}%</div>
              <div className="muted tiny">{s.total_trades} trades</div>
              <div className={`tiny ${toneOf(s.avg_pnl)}`}>Avg: {s.avg_pnl >= 0 ? '+' : ''}{s.avg_pnl}%</div>
            </div>
          );
        })}
      </div>
      {c.per_day?.length > 0 && (
        <>
          <div className="caps muted">Daily Breakdown</div>
          <table className="data-table">
            <thead>
              <tr>
                <th>Date</th>
                <th className="num">Stocks</th>
                <th className="num">LB</th>
                <th className="num">SB</th>
                <th className="num">SC</th>
                <th className="num">LU</th>
              </tr>
            </thead>
            <tbody>
              {c.per_day.map((day, i) => (
                <tr key={i}>
                  <td>{fmtDate(day.signal_date)}</td>
                  <td className="num muted">{day.total_stocks}</td>
                  {SIGNALS.map((sig) => {
                    const s = day[sig] || {};
                    const wr = s.win_rate || 0;
                    const cnt = s.count || 0;
                    const tone = cnt > 0 ? (wr >= 50 ? 'up' : 'down') : 'dim';
                    return (
                      <td key={sig} className={`num ${tone}`}>
                        {cnt > 0 ? wr + '%' : '—'}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </Panel>
  );
}

function SpikeScan({ c }) {
  const maxRate = Math.max(1, ...c.slots.map((s) => s.spike_rate_pct));
  return (
    <Panel title={`OI Spike Scan: ${fmtDate(c.start_date)} to ${fmtDate(c.end_date)} (30-min bars)`}>
      <div className="muted tiny" style={{ marginBottom: 10 }}>
        {c.stocks_scanned} stocks · {c.bars_evaluated} bars · <span className="strong">{c.spike_count} spikes</span> · rule:
        OI up ≥ max({c.settings.min_oi_chg_pct}%, {c.settings.spike_multiple}× stock's median bar move)
      </div>

      <div className="caps muted">Statistics every 30 minutes</div>
      <table className="data-table">
        <thead>
          <tr>
            <th>Time</th>
            <th className="num">Spikes</th>
            <th className="num">Rate</th>
            <th className="num">Up / Down</th>
            <th className="num">Avg OI Δ</th>
            <th className="num">Avg Price Δ</th>
            <th style={{ width: '25%' }} />
          </tr>
        </thead>
        <tbody>
          {c.slots.map((s, i) => (
            <tr key={i}>
              <td>{s.time}</td>
              <td className="num muted">{s.spikes}</td>
              <td className="num muted">{s.spike_rate_pct}%</td>
              <td className="num">
                <span className="up">{s.up}</span> / <span className="down">{s.down}</span>
              </td>
              <td className="num muted">{s.spikes ? '+' + s.avg_oi_chg_pct + '%' : '—'}</td>
              <td className={`num ${toneOf(s.avg_price_chg_pct)}`}>
                {s.spikes ? (s.avg_price_chg_pct >= 0 ? '+' : '') + s.avg_price_chg_pct + '%' : '—'}
              </td>
              <td>
                <div className="bar">
                  <div style={{ width: `${((s.spike_rate_pct / maxRate) * 100).toFixed(1)}%`, background: 'var(--amber)' }} />
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="caps muted" style={{ marginTop: 12 }}>Spikes per day</div>
      <div className="day-chips">
        {c.daily.map((d, i) => (
          <div className="day-chip" key={i}>
            <div className="muted">{fmtDate(d.date)}</div>
            <div className="strong">{d.spikes}</div>
          </div>
        ))}
      </div>

      {c.top_spikes?.length > 0 && (
        <>
          <div className="caps muted" style={{ marginTop: 12 }}>Strongest spikes</div>
          <table className="data-table">
            <thead>
              <tr>
                <th>Symbol</th>
                <th>Date</th>
                <th>Time</th>
                <th className="num">OI Δ</th>
                <th className="num">Price Δ</th>
                <th>Signal</th>
              </tr>
            </thead>
            <tbody>
              {c.top_spikes.slice(0, 25).map((m, i) => (
                <tr key={i}>
                  <td>{m.symbol}</td>
                  <td className="muted">{fmtDate(m.date)}</td>
                  <td className="muted">{m.time}</td>
                  <td className="num amber">+{m.oi_chg_pct}%</td>
                  <td className={`num ${toneOf(m.price_chg_pct)}`}>
                    {m.price_chg_pct >= 0 ? '+' : ''}
                    {m.price_chg_pct}%
                  </td>
                  <td className="muted">{SIG_SHORT[m.signal] || m.signal}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </Panel>
  );
}
