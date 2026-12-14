import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Panel, Btn } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

export default function TelegramLog() {
  const [status, setStatus] = useState('');
  const [entries, setEntries] = useState(null);
  const [error, setError] = useState('');

  async function load() {
    try {
      const d = await api('/api/telegram/log?limit=150');
      setStatus(
        !d.configured
          ? '· not configured (add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to .env)'
          : d.running
            ? '· connected'
            : '· configured but not running (restart the server)'
      );
      setEntries(d.entries || []);
      setError('');
    } catch (e) {
      setError('Failed: ' + e.message);
    }
  }

  useEffect(() => {
    load();
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, []);

  return (
    <Panel
      title={<>Telegram log <span className="dim">{status}</span></>}
      actions={<Btn small onClick={load}>Refresh</Btn>}
      className="span-full"
    >
      <div className="scroll-box tall">
        {error && <div className="red-text">{error}</div>}
        {!entries ? null : entries.length === 0 ? (
          <div className="muted">No Telegram traffic yet. Send /test to the bot.</div>
        ) : (
          entries.map((e, i) => {
            const mine = e.dir === 'out';
            const failed = e.result && e.result.startsWith('failed');
            const tone = failed ? 'red-text' : mine ? 'cyan' : 'green-text';
            return (
              <div key={i} className="tg-entry">
                <span className="dim">{(e.at || '').replace('T', ' ')}</span>
                <span className={`${tone} tg-arrow`}>{mine ? '→ bot' : '← you'}</span>
                <span className="muted">[{e.kind}]</span>
                <div className="tg-text">{e.text}</div>
                {e.result && <div className={`${tone} tiny tg-text`}>{e.result}</div>}
              </div>
            );
          })
        )}
      </div>
    </Panel>
  );
}
