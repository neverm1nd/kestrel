// Stand-in view for tabs that are not ported yet.
export default function Placeholder({ title }) {
  return (
    <div className="card">
      <h2 className="card-title">{title}</h2>
      <p className="muted">Not ported yet. The existing dashboard still serves this tab.</p>
    </div>
  );
}
