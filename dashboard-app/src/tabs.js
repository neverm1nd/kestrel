// Sidebar groups and tabs. Ids match the data-tab values in the current
// dashboard (dashboard/dist/index.html) so routes stay stable during the port.
// The "Daily Report" link in the old sidebar is a separate page, not a tab,
// so it is not listed here.
export const NAV_GROUPS = [
  {
    id: 'today',
    label: 'Today',
    tabs: [
      { id: 'overview', label: 'Dashboard' },
      { id: 'trend', label: 'Day Trend' },
    ],
  },
  {
    id: 'trade',
    label: 'Trade',
    tabs: [
      { id: 'trade', label: 'Proposals' },
      { id: 'positions', label: 'Positions' },
    ],
  },
  {
    id: 'markets',
    label: 'Markets',
    tabs: [
      { id: 'markets', label: 'Global Indices' },
      { id: 'futures', label: 'Index Futures' },
      { id: 'fiidii', label: 'FII / DII' },
      { id: 'holidays', label: 'Holidays' },
    ],
  },
  {
    id: 'options',
    label: 'Options',
    tabs: [
      { id: 'chain', label: 'Option Chain' },
      { id: 'expiries', label: 'Expiries' },
      { id: 'pro', label: 'Expiry Tools' },
      { id: 'odds', label: 'Strike Odds' },
    ],
  },
  {
    id: 'research',
    label: 'Research',
    tabs: [
      { id: 'oiscanner', label: 'OI Scanner' },
      { id: 'chart', label: 'Chart Scanner' },
      { id: 'levels', label: 'Levels' },
      { id: 'ai', label: 'AI Backtest' },
      { id: 'ask', label: 'Ask Kestrel' },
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
      { id: 'settings', label: 'Connect to Kite' },
      { id: 'guide', label: 'Guide' },
    ],
  },
];

export const ALL_TABS = NAV_GROUPS.flatMap((g) => g.tabs);
