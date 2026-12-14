// Sidebar groups and screens, in the order of the trading day. Ids match the PORTED map in App.jsx.
// The six primary groups are the day's workflow. Research & Tools is a collapsible section at the bottom.
export const NAV_GROUPS = [
  {
    id: 'command',
    label: 'Command Center',
    tabs: [{ id: 'overview', label: 'Dashboard' }],
  },
  {
    id: 'bias',
    label: 'Market Bias',
    tabs: [{ id: 'trend', label: 'Day Trend' }],
  },
  {
    id: 'trade',
    label: 'Trade Desk',
    tabs: [
      { id: 'trade', label: 'Proposals' },
      { id: 'positions', label: 'Open Positions' },
    ],
  },
  {
    id: 'options',
    label: 'Options',
    tabs: [
      { id: 'chain', label: 'Option Chain' },
      { id: 'oiscanner', label: 'OI Scanner' },
      { id: 'pro', label: 'Expiry Tools' },
    ],
  },
  {
    id: 'journal',
    label: 'Journal',
    tabs: [
      { id: 'journal', label: 'Trade Journal' },
      { id: 'analytics', label: 'Analytics' },
    ],
  },
  {
    id: 'setup',
    label: 'Setup',
    tabs: [
      { id: 'settings', label: 'Risk & Kite' },
      { id: 'holidays', label: 'Market Calendar' },
      { id: 'telegramlog', label: 'Telegram Log' },
    ],
  },
  {
    id: 'research',
    label: 'Research & Tools',
    tabs: [
      { id: 'markets', label: 'Global Indices' },
      { id: 'fiidii', label: 'FII / DII' },
      { id: 'futures', label: 'Index Futures' },
      { id: 'levels', label: 'Levels' },
      { id: 'chart', label: 'Chart Scanner' },
      { id: 'ai', label: 'AI Backtest' },
      { id: 'ask', label: 'Ask Kestrel' },
      { id: 'expiries', label: 'Expiries' },
      { id: 'odds', label: 'Strike Odds' },
      { id: 'guide', label: 'Guide' },
    ],
  },
];

export const PRIMARY_GROUPS = NAV_GROUPS.filter((g) => g.id !== 'research');
export const RESEARCH_GROUP = NAV_GROUPS.find((g) => g.id === 'research');
export const ALL_TABS = NAV_GROUPS.flatMap((g) => g.tabs);
