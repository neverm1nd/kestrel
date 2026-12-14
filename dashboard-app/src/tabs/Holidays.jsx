import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { Panel } from '../components/ui.jsx';
import { fmtDate } from '../dates.js';

export default function Holidays() {
  const [hidePast, setHidePast] = useState(true);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    api('/api/holidays')
      .then(setData)
      .catch((e) => setError(e.message));
  }, []);

  const today = new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' }); // IST, so the day flips at IST midnight

  return (
    <div className="stack">
      <div className="toolbar">
        <span className="amber caps">Exchange Holidays</span>
        <span className="dim">NSE · BSE · MCX</span>
        <label className="muted tiny" style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6 }}>
          <input type="checkbox" checked={hidePast} onChange={(e) => setHidePast(e.target.checked)} /> Hide past holidays
        </label>
      </div>

      <Panel>
        {error ? (
          <div className="muted">Holiday calendar unavailable: {error}</div>
        ) : !data ? (
          <div className="muted">Loading...</div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Day</th>
                  <th>Holiday</th>
                  <th>NSE / BSE</th>
                  <th>MCX</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {data.holidays.filter((h) => !(hidePast && h.date < today)).map((h) => (
                  <tr key={h.date + h.name} className={h.date < today ? 'past' : ''}>
                    <td className="nowrap">{fmtDate(h.date)}</td>
                    <td>{new Date(h.date + 'T00:00:00').toLocaleDateString('en-US', { weekday: 'short' })}</td>
                    <td className="strong">{h.name}</td>
                    <td>{h.nse_bse}</td>
                    <td>{h.mcx}</td>
                    <td className={h.status.startsWith('Stated') ? 'green-text' : 'amber'}>{h.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {data && (
        <Panel title="Notes">
          {(data.notes || []).map((n, i) => (
            <div key={i}>• {n}</div>
          ))}
          <div className="dim tiny" style={{ marginTop: 8 }}>
            Sources: {Object.values(data.sources || {}).join(' · ')}
          </div>
        </Panel>
      )}
    </div>
  );
}
