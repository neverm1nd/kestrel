// Shared building blocks for the tabs.

export function Panel({ title, badge, actions, children, className = '', bodyClass = '', bodyStyle }) {
  return (
    <section className={`panel ${className}`}>
      {(title || badge || actions) && (
        <header className="panel-header">
          <span className="panel-title">{title}</span>
          <span className="panel-actions">
            {badge}
            {actions}
          </span>
        </header>
      )}
      <div className={`panel-body ${bodyClass}`} style={bodyStyle}>
        {children}
      </div>
    </section>
  );
}

export function Badge({ tone = 'blue', children }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

export function Metric({ label, value, sub, subTone = 'neutral', valueTone = '', small = false }) {
  return (
    <div className="metric">
      <div className="metric-label">{label}</div>
      <div className={`metric-value ${valueTone} ${small ? 'small' : ''}`}>{value}</div>
      {sub !== undefined && <div className={`metric-sub ${subTone}`}>{sub}</div>}
    </div>
  );
}

export function Empty({ children }) {
  return <div className="empty">{children}</div>;
}

export function Btn({ tone = '', small = false, ...rest }) {
  return <button type="button" className={`btn ${tone} ${small ? 'small' : ''}`} {...rest} />;
}

// Columns: [{ key, label, num?, render?(row) }]. Rows are plain objects.
export function DataTable({ columns, rows, rowKey }) {
  return (
    <div className="table-wrap">
      <table className="data-table">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.key} className={c.num ? 'num' : ''}>
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={rowKey ? rowKey(row, i) : i}>
              {columns.map((c) => (
                <td key={c.key} className={`${c.num ? 'num' : ''} ${c.tone ? c.tone(row) : ''}`}>
                  {c.render ? c.render(row) : row[c.key] ?? '--'}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function money(v) {
  if (v == null || isNaN(v)) return '₹0';
  const sign = v < 0 ? '-' : v > 0 ? '+' : '';
  return sign + '₹' + Math.abs(v).toLocaleString('en-IN', { maximumFractionDigits: 0 });
}

export function signedMoney(v) {
  return (v > 0 ? '+' : '') + Number(v || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 });
}

export function toneOf(v) {
  if (v > 0) return 'up';
  if (v < 0) return 'down';
  return 'neutral';
}

export function Select({ value, onChange, options, className = 'input' }) {
  return (
    <select className={className} value={value} onChange={(e) => onChange(e.target.value)}>
      {options.map(([v, label]) => (
        <option key={v} value={v}>
          {label}
        </option>
      ))}
    </select>
  );
}
