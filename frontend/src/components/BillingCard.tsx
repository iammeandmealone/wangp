import React, { useCallback, useEffect, useState } from "react";
import { Button, Card, Tag, Typography } from "antd";
import { api } from "../api";
import type { Subscription, UsageDay } from "../types";

function UsageRow({ label, used, limit }: { label: string; used: number; limit: number }) {
  const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return (
    <div className="billing-usage-row">
      <div className="billing-usage-head">
        <span>{label}</span>
        <span>
          {used} / {limit}
        </span>
      </div>
      <div className="billing-usage-track" role="progressbar" aria-valuenow={used} aria-valuemin={0} aria-valuemax={limit} aria-label={label}>
        <div className="billing-usage-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

/**
 * SaaS plan + usage card (Setup page). Renders nothing on single-tenant
 * installs: it first checks /api/health's user_auth_required flag, which
 * is only true when ANTWAN_REQUIRE_AUTH=1.
 */
export default function BillingCard() {
  const [sub, setSub] = useState<Subscription | null>(null);
  const [history, setHistory] = useState<UsageDay[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const health = await api.health();
      if (!health.user_auth_required) return;
      setSub(await api.subscription());
      setHistory((await api.usageHistory(7)).days);
    } catch {
      /* Stay quiet: the login gate / App-level handling owns auth errors. */
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (!sub) return null;

  const act = async (fn: () => Promise<Subscription>) => {
    setBusy(true);
    setError("");
    try {
      const result = await fn();
      setSub(result);
      // Provider mode: the plan activates only after the provider's
      // webhook confirms payment — send the user to its checkout.
      if (result.checkout_url) {
        window.location.assign(result.checkout_url);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Billing action failed.");
    } finally {
      setBusy(false);
    }
  };

  const periodEnd = sub.period_end ? new Date(sub.period_end) : null;
  const historyMax = history ? Math.max(1, ...history.map((d) => d.jobs)) : 1;

  return (
    <Card
      title="Plan & usage"
      extra={
        <Tag color={sub.plan === "pro" ? "magenta" : "default"}>
          {sub.label}
          {sub.status === "canceled" ? " · cancels at period end" : ""}
        </Tag>
      }
    >
      {sub.unlimited || !sub.limits ? (
        <Typography.Text>
          Admin account — unlimited jobs and Oris messages on this instance.
        </Typography.Text>
      ) : (
        <>
          <UsageRow label="Video jobs today" used={sub.usage.jobs_today} limit={sub.limits.jobs_per_day} />
          <UsageRow label="Active jobs" used={sub.usage.active_jobs} limit={sub.limits.concurrent_jobs} />
          <UsageRow label="Oris messages today" used={sub.usage.oris_messages_today} limit={sub.limits.oris_messages_per_day} />
          {periodEnd && (
            <Typography.Text type="secondary">
              {sub.status === "canceled"
                ? `Pro stays active until ${periodEnd.toLocaleDateString()}, then drops to Free.`
                : `Current period ends ${periodEnd.toLocaleDateString()}.`}
            </Typography.Text>
          )}
        </>
      )}

      {error && (
        <div className="login-error" role="alert" style={{ marginTop: 10 }}>
          {error}
        </div>
      )}

      {history && history.length > 0 && (
        <div className="billing-history">
          <div className="billing-usage-head">
            <span>Video jobs — last 7 days</span>
          </div>
          <div className="billing-history-bars">
            {history.map((d) => (
              <div
                key={d.date}
                className="billing-history-bar"
                title={`${d.date}: ${d.jobs} jobs · ${d.oris_messages} Oris messages`}
                style={{ height: `${Math.max(8, Math.round((d.jobs / historyMax) * 100))}%` }}
              />
            ))}
          </div>
        </div>
      )}

      {sub.status === "pending" && (
        <Typography.Text type="warning" style={{ display: "block", marginBottom: 8 }}>
          Checkout pending — Pro activates as soon as payment confirms.
        </Typography.Text>
      )}
      <div className="billing-actions">
        {sub.plan !== "pro" && !sub.unlimited && (
          <Button type="primary" loading={busy} onClick={() => void act(() => api.subscribe("pro"))}>
            Upgrade to Pro — $12/mo
          </Button>
        )}
        {sub.plan === "pro" && sub.status === "active" && (
          <Button danger loading={busy} onClick={() => void act(() => api.cancelBilling())}>
            Cancel Pro
          </Button>
        )}
        {sub.plan === "pro" && sub.status === "canceled" && (
          <Button type="primary" loading={busy} onClick={() => void act(() => api.subscribe("pro"))}>
            Keep Pro
          </Button>
        )}
      </div>
    </Card>
  );
}
