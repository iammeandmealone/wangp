import React, { useEffect, useRef, useState } from "react";
import { Button, Typography } from "antd";
import { api } from "../api";

/**
 * Email-verification landing page for the signup link
 * (/verify-email?token=…). Standalone like the reset page; verifies
 * once on mount (ref-guarded against StrictMode double effects).
 */
export default function VerifyEmailView() {
  const token = new URLSearchParams(window.location.search).get("token") || "";
  const [state, setState] = useState<"working" | "done" | "error">("working");
  const started = useRef(false);

  useEffect(() => {
    if (!token || started.current) return;
    started.current = true;
    api
      .verifyEmail(token)
      .then(() => setState("done"))
      .catch(() => setState("error"));
  }, [token]);

  return (
    <div className="login-shell">
      <div className="login-card">
        <div className="login-brand">
          <span className="brand-mark studio-brand-mark">A</span>
          <div>
            <div className="studio-brand-name">Antwan</div>
            <div className="studio-brand-sub">AI video studio</div>
          </div>
        </div>
        <Typography.Title level={3} style={{ margin: "4px 0 2px" }}>
          Verify your email
        </Typography.Title>

        {!token ? (
          <div className="login-error" role="alert">
            This verification link is invalid. Request a new one from the sign-in screen.
          </div>
        ) : state === "working" ? (
          <Typography.Text type="secondary">Confirming your email…</Typography.Text>
        ) : state === "done" ? (
          <>
            <div className="login-success" role="status">
              Email verified. Welcome aboard!
            </div>
            <Button type="primary" href="/" block>
              Continue to Antwan
            </Button>
          </>
        ) : (
          <>
            <div className="login-error" role="alert">
              This link is invalid or has expired. Request a fresh one from the sign-in screen.
            </div>
            <Button href="/" block>
              Back to sign in
            </Button>
          </>
        )}
      </div>
    </div>
  );
}
