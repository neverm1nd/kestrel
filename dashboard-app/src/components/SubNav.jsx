// Screens in the active group, as a row across the top of the content.
// Hidden when the group has only one screen.
export default function SubNav({ group, activeTab, onTab }) {
  if (!group || group.tabs.length < 2) return null;
  return (
    <div className="subnav" role="tablist" aria-label={group.label}>
      {group.tabs.map((t) => (
        <button
          type="button"
          role="tab"
          key={t.id}
          aria-selected={t.id === activeTab}
          className={`subtab ${t.id === activeTab ? 'active' : ''}`}
          onClick={() => onTab(t.id)}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}
