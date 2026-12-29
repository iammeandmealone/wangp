import React from "react";
import { Button, Result } from "antd";

/**
 * Last-resort guard: one bad render must not white-screen the whole studio.
 */
interface Props { children?: React.ReactNode }
interface State { error: unknown }

export default class ErrorBoundary extends React.Component<Props, State> {
  constructor(props: Props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error: unknown): State {
    return { error };
  }

  componentDidCatch(error: unknown, info: React.ErrorInfo) {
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
          subTitle={String((this.state.error as { message?: string } | null)?.message || this.state.error)}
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
