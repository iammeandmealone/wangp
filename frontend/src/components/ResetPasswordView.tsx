import React, { useState } from "react";
import { Button, Input, Typography } from "antd";
import { Lock } from "lucide-react";
import { api } from "../api";

/**
 * Password-reset landing page for the emailed link
 * (/reset-password?token=…). Rendered standalone by App (no shell):
 * a signed-out user follows the link here ahead of any login gate.
 */
export default function ResetPasswordView() {
  const token = new URLSearchParams(window.location.search).get("token") || "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);

  const submit = async () => {
    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await api.resetPassword(token, password);
      setDone(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Reset failed. The link may have expired.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-shell">
      <form
        className="login-card"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="login-brand">
          <span className="brand-mark studio-brand-mark">A</span>
          <div>
            <div className="studio-brand-name">Antwan</div>
            <div className="studio-brand-sub">AI video studio</div>
          </div>
        </div>
        <Typography.Title level={3} style={{ margin: "4px 0 2px" }}>
          Set a new password
        </Typography.Title>

        {!token ? (
          <div className="login-error" role="alert">
            This reset link is invalid. Request a new one from the sign-in screen.
          </div>
        ) : done ? (
          <>
            <div className="login-success" role="status">
              Password updated. You can sign in with it now.
            </div>
            <Button type="primary" href="/" block>
              Back to sign in
            </Button>
          </>
        ) : (
          <>
            <label className="login-field">
              <span>New password</span>
              <Input.Password
                autoComplete="new-password"
                placeholder="At least 8 characters"
                prefix={<Lock size={15} />}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </label>
            <label className="login-field">
              <span>Confirm password</span>
              <Input.Password
                autoComplete="new-password"
                placeholder="Repeat it"
                prefix={<Lock size={15} />}
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                required
              />
            </label>
            {error && (
              <div className="login-error" role="alert">
                {error}
              </div>
            )}
            <Button type="primary" htmlType="submit" block loading={busy} disabled={!password || !confirm}>
              Update password
            </Button>
          </>
        )}
      </form>
    </div>
  );
}
