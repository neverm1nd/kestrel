import { motion } from 'framer-motion';
import { NAV_GROUPS } from '../tabs.js';

export default function Sidebar({ activeTab, onSelect }) {
  return (
    <nav className="sidebar" aria-label="Main">
      <div className="brand">Kestrel</div>
      {NAV_GROUPS.map((group) => (
        <div className="nav-group" key={group.id}>
          <div className="nav-group-label">{group.label}</div>
          {group.tabs.map((tab) => {
            const active = tab.id === activeTab;
            return (
              <button
                key={tab.id}
                type="button"
                className={`nav-item${active ? ' active' : ''}`}
                aria-current={active ? 'page' : undefined}
                onClick={() => onSelect(tab.id)}
              >
                {active && (
                  <motion.span
                    layoutId="nav-indicator"
                    className="nav-indicator"
                    transition={{ type: 'spring', stiffness: 500, damping: 40 }}
                  />
                )}
                <span className="nav-label">{tab.label}</span>
              </button>
            );
          })}
        </div>
      ))}
    </nav>
  );
}
