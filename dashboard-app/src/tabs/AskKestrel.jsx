import { useEffect, useRef, useState } from 'react';
import { api } from '../api.js';
import { Btn } from '../components/ui.jsx';

const CHIPS = [
  'Why is BankNifty trading far above its max pain?',
  'What do FII and DII flows say right now?',
  'What do overseas futures suggest for the Indian open?',
  'Any holidays or expiry shifts this week?',
];

export default function AskKestrel() {
  const [messages, setMessages] = useState([]); // { id, role, text, pending?, error? }
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  const logRef = useRef(null);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  function push(role, text, extra = {}) {
    const id = ++seq.current;
    setMessages((m) => [...m, { id, role, text, ...extra }]);
    return id;
  }

  function patch(id, changes) {
    setMessages((m) => m.map((x) => (x.id === id ? { ...x, ...changes } : x)));
  }

  async function send(question) {
    const q = question.trim();
    if (!q || busy) return;
    setBusy(true);
    setInput('');
    push('user', q);
    const pendingId = push('assistant', 'Reading the live snapshot…', { pending: true });
    try {
      const d = await api('/api/ask', { method: 'POST', body: { question: q, session_id: 'default' } });
      patch(pendingId, {
        pending: false,
        text:
          d.answer +
          '\n\n— snapshot ' +
          (d.as_of_ist || '') +
          (d.kite_connected ? '' : ' (Kite not connected: option chains and index futures left out)'),
      });
    } catch (e) {
      patch(pendingId, { pending: false, error: true, text: 'Could not answer: ' + e.message });
    } finally {
      setBusy(false);
    }
  }

  function newChat() {
    setMessages([]);
    api('/api/ask/reset?session_id=default', { method: 'POST' }).catch(() => {});
  }

  function onKey(e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send(input);
    }
  }

  return (
    <div className="stack">
      <div className="toolbar wrap">
        <span className="amber caps">Ask Kestrel</span>
        <span className="dim">every question is answered with a live snapshot of chains, futures, FII/DII and headlines</span>
        <span className="grow" />
        <Btn small onClick={newChat}>New chat</Btn>
      </div>

      <div className="chips">
        {CHIPS.map((c) => (
          <button key={c} type="button" className="chip-static clickable" onClick={() => send(c)} disabled={busy}>
            {c}
          </button>
        ))}
      </div>

      <div className="ask-log" ref={logRef}>
        {messages.map((m) => (
          <div key={m.id} className={`ask-msg ${m.role} ${m.pending ? 'pending' : ''} ${m.error ? 'error' : ''}`}>
            {m.text}
          </div>
        ))}
      </div>

      <div className="ask-input-row">
        <textarea
          rows={2}
          className="textarea grow"
          placeholder="Ask anything about the market, positions or numbers on screen…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKey}
        />
        <button type="button" className="btn primary ask-send" onClick={() => send(input)} disabled={busy}>
          Ask
        </button>
      </div>
      <div className="dim tiny">
        Enter to send · Shift+Enter for a new line · Answers are analysis, not instructions. Check the numbers before acting.
      </div>
    </div>
  );
}
