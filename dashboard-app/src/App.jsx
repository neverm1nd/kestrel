import { useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { StoreProvider, useStore } from './store.jsx';
import ErrorBoundary from './components/ErrorBoundary.jsx';
import Sidebar from './components/Sidebar.jsx';
import Topbar from './components/Topbar.jsx';
import Placeholder from './tabs/Placeholder.jsx';
import Overview from './tabs/Overview.jsx';
import DayTrend from './tabs/DayTrend.jsx';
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
import ChartScanner from './tabs/ChartScanner.jsx';
import Levels from './tabs/Levels.jsx';
import AIBacktest from './tabs/AIBacktest.jsx';
import AskKestrel from './tabs/AskKestrel.jsx';
import Journal from './tabs/Journal.jsx';
import Analytics from './tabs/Analytics.jsx';
import Settings from './tabs/Settings.jsx';
import Guide from './tabs/Guide.jsx';
import TelegramLog from './tabs/TelegramLog.jsx';
import SubNav from './components/SubNav.jsx';
import { ALL_TABS, NAV_GROUPS } from './tabs.js';

// Every sidebar tab maps to its view.
const PORTED = {
  overview: Overview,
  trend: DayTrend,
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
  chart: ChartScanner,
  levels: Levels,
  ai: AIBacktest,
  ask: AskKestrel,
  journal: Journal,
  analytics: Analytics,
  settings: Settings,
  guide: Guide,
  telegramlog: TelegramLog,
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

const STORE_KEY = 'kestrel.lastTabByGroup';

function readLastTabs() {
  try {
    return JSON.parse(localStorage.getItem(STORE_KEY) || '{}');
  } catch {
    return {};
  }
}

function groupOfTab(tabId) {
  return NAV_GROUPS.find((g) => g.tabs.some((t) => t.id === tabId)) ?? NAV_GROUPS[0];
}

function Shell() {
  const [activeTab, setActiveTabState] = useState('overview');
  const [menuOpen, setMenuOpen] = useState(false);   // phones: the screen list opens as a drawer
  const [lastTabs, setLastTabs] = useState(readLastTabs);
  const group = groupOfTab(activeTab);
  const current = ALL_TABS.find((t) => t.id === activeTab) ?? ALL_TABS[0];
  const Port = PORTED[current.id];

  // Moving to a screen remembers it for its group.
  function setTab(tabId) {
    setActiveTabState(tabId);
    const g = groupOfTab(tabId);
    setLastTabs((prev) => {
      const next = { ...prev, [g.id]: tabId };
      try {
        localStorage.setItem(STORE_KEY, JSON.stringify(next));
      } catch {
        // Storage is optional; the screen still changes.
      }
      return next;
    });
  }

  // Clicking a group opens the screen you last used in it.
  function setGroup(groupId) {
    const g = NAV_GROUPS.find((x) => x.id === groupId);
    if (!g) return;
    const remembered = lastTabs[g.id];
    const target = g.tabs.some((t) => t.id === remembered) ? remembered : g.tabs[0].id;
    setTab(target);
  }

  return (
    <div className="app">
      <ConnectionBanner />
      <Topbar onMenu={() => setMenuOpen((o) => !o)} />
      <div className="shell">
        <Sidebar
          activeGroupId={group.id}
          activeTabId={activeTab}
          open={menuOpen}
          onGroup={(id) => { setGroup(id); setMenuOpen(false); }}
          onTab={(id) => { setTab(id); setMenuOpen(false); }}
        />
        {menuOpen && <div className="menu-scrim" onClick={() => setMenuOpen(false)} aria-hidden="true" />}
        <div className="main-col">
          <SubNav group={group} activeTab={activeTab} onTab={setTab} />
          <main className="content">
            <AnimatePresence mode="wait">
              <motion.div
                key={current.id}
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -6 }}
                transition={{ duration: 0.15 }}
              >
                <ErrorBoundary resetKey={current.id}>
                  {Port ? <Port onNavigate={setTab} /> : <Placeholder title={current.label} />}
                </ErrorBoundary>
              </motion.div>
            </AnimatePresence>
          </main>
        </div>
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
