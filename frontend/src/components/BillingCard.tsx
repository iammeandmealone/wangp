import React, { useCallback, useEffect, useState } from "react";
import { Button, Card, Tag, Typography } from "antd";
import { api } from "../api";
import type { Subscription } from "../types";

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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const health = await api.health();
      if (!health.user_auth_required) return;
      setSub(await api.subscription());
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
      setSub(await fn());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Billing action failed.");
    } finally {
      setBusy(false);
    }
  };

  const periodEnd = sub.period_end ? new Date(sub.period_end) : null;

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
