import React from "react";
import { Button, Result } from "antd";

/**
 * Last-resort guard: one bad render must not white-screen the whole studio.
 */
export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    // eslint-disable-next-line no-console
    console.error("Antwan studio error:", error, info?.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="studio-content">
        <Result
          status="500"
          title="Something went wrong"
          subTitle={String(this.state.error?.message || this.state.error)}
          extra={[
            <Button
              type="primary"
              key="retry"
              onClick={() => this.setState({ error: null })}
            >
              Try again
            </Button>,
            <Button key="reload" onClick={() => window.location.reload()}>
              Reload studio
            </Button>,
          ]}
        />
      </div>
    );
  }
}
