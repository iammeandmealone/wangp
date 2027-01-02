import React, { useCallback, useEffect, useState } from "react";
import { Button, Card, Input, Space, Tag, Typography } from "antd";
import { api, setToken } from "../api";
import type { User } from "../types";

/**
 * Account self-management (Setup page, SaaS mode only): change password
 * and email. Health-gated like BillingCard so single-tenant installs
 * never see it. Changing the password revokes other sessions server-side
 * and returns a fresh token, which we adopt to stay signed in here.
 */
export default function AccountCard() {
  const [user, setUser] = useState<User | null>(null);
  const [curPw, setCurPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [emailPw, setEmailPw] = useState("");
  const [newEmail, setNewEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(async () => {
    try {
      const health = await api.health();
      if (!health.user_auth_required) return;
      setUser((await api.me()).user);
    } catch {
      /* the login gate owns auth errors */
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (!user) return null;

  const run = async (fn: () => Promise<void>, okNote: string) => {
    setBusy(true);
    setError("");
    setNote("");
    try {
      await fn();
      setNote(okNote);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Action failed.");
    } finally {
      setBusy(false);
    }
  };

  const submitPassword = () =>
    run(async () => {
      if (newPw !== confirmPw) throw new Error("New passwords do not match.");
      const res = await api.changePassword(curPw, newPw);
      setToken(res.token);
      setUser(res.user);
      setCurPw("");
      setNewPw("");
      setConfirmPw("");
    }, "Password changed. Other sessions were signed out.");

  const submitEmail = () =>
    run(async () => {
      const res = await api.changeEmail(emailPw, newEmail.trim());
      setUser(res.user);
      setEmailPw("");
      setNewEmail("");
    }, "Email updated. We sent a verification link to the new address.");

  const resend = () =>
    run(async () => {
      await api.resendVerification(user.email);
    }, "Verification email sent.");

  return (
    <Card
      title="Account"
      extra={
        <Tag color={user.is_verified ? "green" : "warning"}>
          {user.is_verified ? "email verified" : "email unverified"}
        </Tag>
      }
    >
      <Typography.Text type="secondary">
        Signed in as {user.email}
        {!user.is_verified && (
          <>
            {" "}—{" "}
            <Button type="link" size="small" style={{ padding: 0 }} onClick={() => void resend()}>
              resend verification
            </Button>
          </>
        )}
      </Typography.Text>

      {error && (
        <div className="login-error" role="alert" style={{ marginTop: 12 }}>
          {error}
        </div>
      )}
      {note && (
        <div className="login-success" role="status" style={{ marginTop: 12 }}>
          {note}
        </div>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submitPassword();
        }}
        style={{ marginTop: 16, display: "flex", flexDirection: "column", gap: 12 }}
      >
        <Typography.Text strong>Change password</Typography.Text>
        <label className="login-field">
          <span>Current password</span>
          <Input.Password autoComplete="current-password" value={curPw} onChange={(e) => setCurPw(e.target.value)} required />
        </label>
        <label className="login-field">
          <span>New password</span>
          <Input.Password autoComplete="new-password" placeholder="At least 8 characters" value={newPw} onChange={(e) => setNewPw(e.target.value)} required />
        </label>
        <label className="login-field">
          <span>Confirm new password</span>
          <Input.Password autoComplete="new-password" value={confirmPw} onChange={(e) => setConfirmPw(e.target.value)} required />
        </label>
        <Space>
          <Button type="primary" htmlType="submit" loading={busy} disabled={!curPw || !newPw || !confirmPw}>
            Change password
          </Button>
        </Space>
      </form>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submitEmail();
        }}
        style={{ marginTop: 20, display: "flex", flexDirection: "column", gap: 12 }}
      >
        <Typography.Text strong>Change email</Typography.Text>
        <label className="login-field">
          <span>New email</span>
          <Input type="email" autoComplete="email" placeholder="you@example.com" value={newEmail} onChange={(e) => setNewEmail(e.target.value)} required />
        </label>
        <label className="login-field">
          <span>Current password</span>
          <Input.Password autoComplete="current-password" value={emailPw} onChange={(e) => setEmailPw(e.target.value)} required />
        </label>
        <Space>
          <Button htmlType="submit" loading={busy} disabled={!emailPw || !newEmail.trim()}>
            Change email
          </Button>
        </Space>
      </form>
    </Card>
  );
}
