import React, { useEffect, useState } from "react";
import { Button, Input, Typography } from "antd";
import { Lock, Mail, UserRound } from "lucide-react";
import { api, setToken } from "../api";
import type { User } from "../types";

/**
 * SaaS sign-in gate. Shown by App only when the backend reports
 * `user_auth_required` (ANTWAN_REQUIRE_AUTH=1) and no valid token is stored;
 * the single-tenant default never sees it.
 */
export default function LoginView({ onSuccess }: { onSuccess: (user: User) => void }) {
  const [mode, setMode] = useState<"login" | "register" | "forgot" | "resend">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState(false);
  const [regOpen, setRegOpen] = useState(true);
  useEffect(() => {
    api
      .health()
      .then((h) => {
        if (h.registration_open === false) setRegOpen(false);
      })
      .catch(() => {});
  }, []);

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      if (mode === "forgot") {
        await api.forgotPassword(email.trim());
        setSent(true);
        return;
      }
      if (mode === "resend") {
        await api.resendVerification(email.trim());
        setSent(true);
        return;
      }
      const res =
        mode === "login"
          ? await api.login(email.trim(), password)
          : await api.register(email.trim(), password);
      setToken(res.token);
      onSuccess(res.user);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Sign-in failed. Please try again.");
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
          {mode === "login" ? "Welcome back" : mode === "forgot" ? "Reset your password" : mode === "resend" ? "Resend verification email" : "Create your account"}
        </Typography.Title>
        <Typography.Text type="secondary">
          {mode === "login"
            ? "Sign in to your studio."
            : mode === "forgot"
              ? "Enter your email and we'll send you a reset link."
              : mode === "resend"
                ? "We'll send a fresh verification link if the account still needs one."
                : "Your jobs and chats stay private to your account."}
        </Typography.Text>

        <div className="login-mode-switch" role="tablist" aria-label="Sign in or create account">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "login"}
            className={`login-mode-btn ${mode === "login" ? "active" : ""}`}
            onClick={() => { setMode("login"); setError(""); }}
          >
            <UserRound size={14} /> Sign in
          </button>
          {regOpen && (
            <button
              type="button"
              role="tab"
              aria-selected={mode === "register"}
              className={`login-mode-btn ${mode === "register" ? "active" : ""}`}
              onClick={() => { setMode("register"); setError(""); }}
            >
              Create account
            </button>
          )}
        </div>

        <label className="login-field">
          <span>Email</span>
          <Input
            type="email"
            autoComplete="email"
            placeholder="you@example.com"
            prefix={<Mail size={15} />}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
        </label>
        {(mode === "login" || mode === "register") && (
          <label className="login-field">
            <span>Password</span>
            <Input.Password
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              placeholder={mode === "login" ? "Your password" : "At least 8 characters"}
              prefix={<Lock size={15} />}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </label>
        )}
        {mode === "login" && (
          <button
            type="button"
            className="login-forgot-link"
            onClick={() => { setMode("forgot"); setError(""); setSent(false); }}
          >
            Forgot password?
          </button>
        )}
        {mode === "login" && (
          <button
            type="button"
            className="login-forgot-link"
            onClick={() => { setMode("resend"); setError(""); setSent(false); }}
          >
            Resend verification email
          </button>
        )}

        {error && (
          <div className="login-error" role="alert">
            {error}
          </div>
        )}

        {sent && (mode === "forgot" || mode === "resend") ? (
          <>
            <div className="login-success" role="status">
              {mode === "resend"
                ? "If the account still needs verification, a new link is on its way."
                : "If an account exists for that email, a reset link is on its way."}
            </div>
            <Button
              type="default"
              block
              onClick={() => { setMode("login"); setSent(false); }}
            >
              Back to sign in
            </Button>
          </>
        ) : (
          <Button
            type="primary"
            htmlType="submit"
            block
            loading={busy}
            disabled={!email.trim() || ((mode === "login" || mode === "register") && !password)}
          >
            {mode === "login"
              ? "Sign in"
              : mode === "forgot"
                ? "Email me a reset link"
                : mode === "resend"
                  ? "Resend verification email"
                  : "Create account"}
          </Button>
        )}
        <a className="login-showcase-link" href="/showcase">
          Browse the showcase →
        </a>
      </form>
    </div>
  );
}
