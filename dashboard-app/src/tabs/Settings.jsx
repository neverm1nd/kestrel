import { useEffect, useRef, useState } from 'react';
import { api } from '../api.js';
import { useStore } from '../store.jsx';
import { Panel, Btn, Badge, Empty } from '../components/ui.jsx';
import TelegramLog from './TelegramLog.jsx';

export default function Settings() {
  const { kite, log, refreshKite, syncAll, logs } = useStore();
  const [loginUrl, setLoginUrl] = useState('');
  const [token, setToken] = useState('');
  const consoleRef = useRef(null);

  // The login window posts back when Kite login completes.
  useEffect(() => {
    function onMessage(e) {
      if (e.origin !== window.location.origin || e.data !== 'kite-connected') return;
      log('Kite login completed in the other tab', 'success');
      refreshKite();
    }
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [log, refreshKite]);

  useEffect(() => {
    const el = consoleRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [logs]);

  async function afterConnect() {
    await syncAll();
    refreshKite();
  }

  // Log in to Kite: open the login page, unless already logged in for today.
  async function oneClick() {
    try {
      const d = await api('/api/kite/login');
      if (d.status === 'already_authenticated') {
        log('Already logged in for today', 'success');
        refreshKite();
        return;
      }
      const w = window.open(d.login_url, '_blank');
      if (!w) log('Pop-up blocked. Allow pop-ups for Kestrel, or use the manual login link.', 'warn');
      else log('Log in on the Kite page. Kestrel reconnects when you return.', 'warn');
    } catch {
      // The console shows the error.
    }
  }

  // Manual: get the login URL to open yourself.
  async function manualLogin() {
    try {
      const d = await api('/api/kite/login');
      if (d.status === 'already_authenticated') {
        log('Already authenticated for today!', 'success');
        await afterConnect();
        return;
      }
      setLoginUrl(d.login_url);
      log('Login URL generated: open it in your browser', 'warn');
    } catch {
      // The console shows the error.
    }
  }

  async function connect() {
    const t = token.trim();
    if (!t) {
      log('Enter the request_token first', 'warn');
      return;
    }
    try {
      const d = await api('/api/kite/session?request_token=' + encodeURIComponent(t), { method: 'POST' });
      log('Connected to Kite as ' + (d.user_name || d.user_id), 'success');
      setLoginUrl('');
      setToken('');
      await afterConnect();
    } catch {
      // The console shows the error.
    }
  }

  async function disconnect() {
    try {
      await api('/api/kite/disconnect', { method: 'POST' });
      log('Disconnected from Kite', 'warn');
      refreshKite();
    } catch {
      // The console shows the error.
    }
  }

  let badge;
  if (kite.authenticated) badge = <Badge tone="green">Connected</Badge>;
  else if (kite.available) badge = <Badge tone="amber">Not Authenticated</Badge>;
  else if (kite.apiOnline) badge = <Badge tone="red">Package Missing</Badge>;
  else badge = <Badge tone="red">Disconnected</Badge>;

  return (
    <div className="grid-2">
      <Panel title="Kite Connect" badge={badge}>
        {kite.authenticated ? (
          <>
            <div className="tile-grid">
              <div className="tile">
                <div className="tile-label">User</div>
                <div className="tile-value small">{kite.userName || '--'}</div>
              </div>
              <div className="tile">
                <div className="tile-label">Status</div>
                <div className="tile-value small up">Connected</div>
              </div>
            </div>
            <Btn tone="danger" onClick={disconnect}>Disconnect</Btn>
          </>
        ) : (
          <>
            <p className="muted small-text">
              Connect to Zerodha Kite for live market data and order placement. You need{' '}
              <code>APIKey.txt</code> and <code>APISecret.txt</code> in <code>D:\ZerodhaTrading\</code>
            </p>
            <div className="stack-sm">
              <Btn tone="primary" onClick={oneClick} style={{ width: '100%' }}>Log in to Kite</Btn>
              <Btn onClick={manualLogin} style={{ width: '100%' }}>Manual: get login URL</Btn>
              {loginUrl && (
                <div className="console-box">
                  <a href={loginUrl} target="_blank" rel="noopener noreferrer">{loginUrl}</a>
                  <p className="muted small-text">
                    Open the link above, log in, then paste the request_token from the redirect URL:
                  </p>
                </div>
              )}
              <div className="inline-row">
                <label className="field grow">
                  <span className="field-label">Request Token</span>
                  <input type="text" className="input wide" placeholder="Paste request_token here"
                    value={token} onChange={(e) => setToken(e.target.value)} />
                </label>
                <Btn tone="green" onClick={connect}>Step 2: Connect</Btn>
              </div>
            </div>
          </>
        )}
      </Panel>

      <Panel title="System Console">
        <div className="console" ref={consoleRef}>
          {logs.length === 0 ? (
            <Empty>No messages yet</Empty>
          ) : (
            logs.map((l) => (
              <div key={l.id} className={`console-line ${l.level}`}>
                [{l.ts}] {l.msg}
              </div>
            ))
          )}
        </div>
      </Panel>
      <TelegramLog />
    </div>
  );
}
