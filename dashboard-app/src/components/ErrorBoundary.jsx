import { Component } from 'react';

// Stops one screen's render error from blanking the whole app. The rest of the navigation keeps working,
// and the error is logged to the console. Changing resetKey (the tab) clears it.
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error('Screen render failed', error, info);
  }

  componentDidUpdate(prev) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  render() {
    if (this.state.error) {
      return (
        <section className="panel">
          <div className="red-text">This screen hit an error and was stopped. The rest of the app still works.</div>
          <div className="muted tiny" style={{ marginTop: 6 }}>{String(this.state.error?.message || this.state.error)}</div>
        </section>
      );
    }
    return this.props.children;
  }
}
