import { useMemo, useState } from 'react';
import { NAV_GROUPS, PRIMARY_GROUPS, RESEARCH_GROUP } from '../tabs.js';

// Left rail: the six workflow groups in trading-day order, then a collapsible Research & Tools section.
// The active group's screens appear in the sub-navigation bar. The search box jumps straight to any screen.
export default function Sidebar({ activeGroupId, activeTabId, open = false, onGroup, onTab }) {
  const [query, setQuery] = useState('');
  const [researchOpen, setResearchOpen] = useState(activeGroupId === RESEARCH_GROUP.id);

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return null;
    return NAV_GROUPS.flatMap((g) =>
      g.tabs.filter((t) => t.label.toLowerCase().includes(q)).map((t) => ({ group: g, tab: t }))
    );
  }, [query]);

  function pick(match) {
    onTab(match.tab.id);
    setQuery('');
  }

  return (
    <nav className={`sidebar ${open ? 'open' : ''}`} aria-label="Main">
      <div className="brand">Kestrel</div>

      <input
        className="find"
        type="search"
        placeholder="Find a screen"
        aria-label="Find a screen"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && matches?.[0]) pick(matches[0]);
          if (e.key === 'Escape') setQuery('');
        }}
      />

      {matches ? (
        <div className="find-results">
          {matches.length === 0 && <div className="find-empty">No screen matches.</div>}
          {matches.map(({ group, tab }) => (
            <button type="button" className="find-item" key={tab.id} onClick={() => pick({ group, tab })}>
              <span className="find-tab">{tab.label}</span>
              <span className="find-group">{group.label}</span>
            </button>
          ))}
        </div>
      ) : (
        <>
          <div className="group-list">
            {PRIMARY_GROUPS.map((g) => (
              <button
                type="button"
                key={g.id}
                className={`group-item ${g.id === activeGroupId ? 'active' : ''}`}
                aria-current={g.id === activeGroupId ? 'page' : undefined}
                onClick={() => onGroup(g.id)}
              >
                <span>{g.label}</span>
                <span className="group-count">{g.tabs.length}</span>
              </button>
            ))}
          </div>

          <div className="research-block">
            <button
              type="button"
              className="group-item research-toggle"
              aria-expanded={researchOpen}
              onClick={() => setResearchOpen((o) => !o)}
            >
              <span>{researchOpen ? '▾' : '▸'} {RESEARCH_GROUP.label}</span>
              <span className="group-count">{RESEARCH_GROUP.tabs.length}</span>
            </button>
            {researchOpen &&
              RESEARCH_GROUP.tabs.map((t) => (
                <button
                  type="button"
                  key={t.id}
                  className={`find-item research-item ${t.id === activeTabId ? 'active' : ''}`}
                  onClick={() => onTab(t.id)}
                >
                  <span className="find-tab">{t.label}</span>
                </button>
              ))}
          </div>
        </>
      )}
    </nav>
  );
}
