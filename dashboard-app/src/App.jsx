import { useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { StoreProvider, useStore } from './store.jsx';
import Sidebar from './components/Sidebar.jsx';
import Topbar from './components/Topbar.jsx';
import Placeholder from './tabs/Placeholder.jsx';
import Overview from './tabs/Overview.jsx';
import Proposals from './tabs/Proposals.jsx';
import Positions from './tabs/Positions.jsx';
import Markets from './tabs/Markets.jsx';
import Futures from './tabs/Futures.jsx';
import FiiDii from './tabs/FiiDii.jsx';
import Holidays from './tabs/Holidays.jsx';
import OptionChain from './tabs/OptionChain.jsx';
import Expiries from './tabs/Expiries.jsx';
import ExpiryTools from './tabs/ExpiryTools.jsx';
import StrikeOdds from './tabs/StrikeOdds.jsx';
import OIScanner from './tabs/OIScanner.jsx';
import Levels from './tabs/Levels.jsx';
import AIBacktest from './tabs/AIBacktest.jsx';
import AskKestrel from './tabs/AskKestrel.jsx';
import Journal from './tabs/Journal.jsx';
import Analytics from './tabs/Analytics.jsx';
import Settings from './tabs/Settings.jsx';
import Guide from './tabs/Guide.jsx';
import { ALL_TABS } from './tabs.js';

// Every sidebar tab maps to its view.
const PORTED = {
  overview: Overview,
  trade: Proposals,
  positions: Positions,
  markets: Markets,
  futures: Futures,
  fiidii: FiiDii,
  holidays: Holidays,
  chain: OptionChain,
  expiries: Expiries,
  pro: ExpiryTools,
  odds: StrikeOdds,
  oiscanner: OIScanner,
  levels: Levels,
  ai: AIBacktest,
  ask: AskKestrel,
  journal: Journal,
  analytics: Analytics,
  settings: Settings,
  guide: Guide,
};

function ConnectionBanner() {
  const { health } = useStore();
  if (!health || health.status !== 'offline') return null;
  const since = health.since
    ? new Date(health.since).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })
    : '';
  return (
    <div className="conn-banner" role="status">
      No connection to Kite since {since}. Retrying automatically. Stop-loss exits and auto-flatten are paused.
      Check Kite on your phone.
    </div>
  );
}

function Shell() {
  const [activeTab, setActiveTab] = useState('overview');
  const current = ALL_TABS.find((t) => t.id === activeTab) ?? ALL_TABS[0];
  const Port = PORTED[current.id];

  return (
    <div className="app">
      <ConnectionBanner />
      <Topbar />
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
    </div>
  );
}

export default function App() {
  return (
    <StoreProvider>
      <Shell />
    </StoreProvider>
  );
}
