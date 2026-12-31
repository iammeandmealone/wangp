import React from "react";
import { Button, Result } from "antd";

/**
 * Last-resort guard: one bad render must not white-screen the whole studio.
 */
interface Props {
  children?: React.ReactNode;
  /** Changes with the route (wired in main.tsx): navigating resets a
   *  caught error, so the back button can recover the studio. */
  locationKey?: string;
}
interface State { error: unknown }

export default class ErrorBoundary extends React.Component<Props, State> {
  constructor(props: Props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error: unknown): State {
    return { error };
  }

  componentDidUpdate(prevProps: Props) {
    if (prevProps.locationKey !== this.props.locationKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  componentDidCatch(error: unknown, info: React.ErrorInfo) {
    // eslint-disable-next-line no-console
    console.error("Antwan studio error:", error, info?.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    const err: unknown = this.state.error;
    const detail = err instanceof Error ? err.message
      : typeof err === "string" ? err : "";
    return (
      <div className="studio-content">
        <Result
          status="500"
          title="Something went wrong"
          subTitle={detail || "Something unexpected happened"}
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
