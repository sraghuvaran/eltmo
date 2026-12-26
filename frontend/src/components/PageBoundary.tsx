import { Component, type ReactNode } from 'react'

/** If what is inside throws while rendering, show the message and a way out instead of a white screen. */
export class PageBoundary extends Component<{ children: ReactNode; whole?: boolean }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError(error: Error) { return { error } }
  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="panel" style={{ margin: 16 }}>
        <h2>{this.props.whole ? 'Eltmo hit an error' : 'This page hit an error'}</h2>
        <div className="error">{this.state.error.message}</div>
        <p className="hint">{this.props.whole ? 'Reloading usually fixes it, for example after an update.' : 'The rest of the app still works. Try again, or open another page.'}</p>
        <div className="row">
          <button onClick={() => this.setState({ error: null })}>Try again</button>
          <button className="ghost" onClick={() => window.location.reload()}>Reload the page</button>
        </div>
      </div>
    )
  }
}
