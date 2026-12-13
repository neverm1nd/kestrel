import { useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import Sidebar from './components/Sidebar.jsx';
import Placeholder from './tabs/Placeholder.jsx';
import Overview from './tabs/Overview.jsx';
import { ALL_TABS } from './tabs.js';

// Tabs ported so far. Everything else still shows the placeholder.
const PORTED = { overview: Overview };

export default function App() {
  const [activeTab, setActiveTab] = useState('overview');
  const current = ALL_TABS.find((t) => t.id === activeTab) ?? ALL_TABS[0];
  const Port = PORTED[current.id];

  return (
    <div className="shell">
      <Sidebar activeTab={activeTab} onSelect={setActiveTab} />
      <main className="content">
        <AnimatePresence mode="wait">
          <motion.div
            key={current.id}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            transition={{ duration: 0.15 }}
          >
            {Port ? <Port /> : <Placeholder title={current.label} />}
          </motion.div>
        </AnimatePresence>
      </main>
    </div>
  );
}
