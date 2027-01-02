import React, { useCallback, useEffect, useState } from "react";
import { Button, Card, Popconfirm, Space, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { api, authHeaders } from "../api";
import type { AdminOverview, AdminUser, AuditEvent } from "../types";

/**
 * Instance admin panel (Setup page, below Billing). Invisible to
 * non-admins: the probe fetch uses raw fetch (no toast/event side
 * effects) and a 403 simply leaves the panel unmounted. Actions go
 * through the typed API client once access is confirmed.
 */
export default function AdminView() {
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const probe = await fetch("/api/admin/users", { headers: authHeaders() });
      if (!probe.ok) return; // non-admin / signed out: stay invisible
      const [u, o, a] = await Promise.all([api.adminUsers(), api.adminOverview(), api.adminAudit(20)]);
      setUsers(u.users);
      setOverview(o);
      setAudit(a.events);
    } catch {
      /* silent: see probe comment */
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (!users) return null;

  const act = async (id: number, fn: () => Promise<unknown>) => {
    setBusyId(id);
    setError("");
    try {
      await fn();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Admin action failed.");
    } finally {
      setBusyId(null);
    }
  };

  const columns: ColumnsType<AdminUser> = [
    {
      title: "Account",
      dataIndex: "email",
      key: "email",
      render: (email: string, row) => (
        <Space>
          <span>{email}</span>
          {row.is_admin && <Tag color="blue">admin</Tag>}
          {row.is_disabled && <Tag color="error">disabled</Tag>}
        </Space>
      ),
    },
    {
      title: "Plan",
      key: "plan",
      render: (_: unknown, row) => (
        <Tag color={row.plan === "pro" ? "magenta" : row.plan === "admin" ? "blue" : "default"}>
          {row.plan}
          {row.subscription_status === "canceled" ? " · canceling" : ""}
        </Tag>
      ),
    },
    { title: "Jobs today", dataIndex: "jobs_today", key: "jobs_today" },
    {
      title: "Actions",
      key: "actions",
      render: (_: unknown, row) => (
        <Space wrap>
          {row.plan !== "pro" && (
            <Button
              size="small"
              loading={busyId === row.id}
              onClick={() => void act(row.id, () => api.adminSetPlan(row.id, "pro"))}
            >
              Grant Pro
            </Button>
          )}
          {row.is_disabled ? (
            <Button
              size="small"
              loading={busyId === row.id}
              onClick={() => void act(row.id, () => api.adminEnable(row.id))}
            >
              Enable
            </Button>
          ) : (
            <Popconfirm
              title="Disable this account?"
              description="They will be signed out immediately."
              okText="Disable"
              okButtonProps={{ danger: true }}
              onConfirm={() => void act(row.id, () => api.adminDisable(row.id))}
            >
              <Button size="small" danger loading={busyId === row.id}>
                Disable
              </Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  return (
    <Card title="Instance admin">
      {overview && (
        <div className="admin-stats">
          {[
            ["Users", overview.users],
            ["Admins", overview.admins],
            ["Pro subscriptions", overview.pro_subscriptions],
            ["Disabled", overview.disabled],
            ["Jobs today", overview.jobs_today],
          ].map(([label, value]) => (
            <div key={label} className="admin-stat">
              <div className="admin-stat-value">{value}</div>
              <div className="admin-stat-label">{label}</div>
            </div>
          ))}
        </div>
      )}
      {error && (
        <div className="login-error" role="alert" style={{ marginBottom: 12 }}>
          {error}
        </div>
      )}
      <Table<AdminUser>
        rowKey="id"
        columns={columns}
        dataSource={users}
        pagination={false}
        size="small"
      />
      {audit.length > 0 && (
        <>
          <Typography.Title level={5} style={{ margin: "18px 0 8px" }}>
            Recent activity
          </Typography.Title>
          <div className="admin-audit">
            {audit.map((e) => (
              <div key={e.id} className="admin-audit-row">
                <span className="admin-audit-time">{new Date(e.created_at).toLocaleString()}</span>
                <span className="admin-audit-action">{e.action}</span>
                <span>{e.actor_email}</span>
                {e.target && <span>→ {e.target}</span>}
                {e.detail && <span>({e.detail})</span>}
              </div>
            ))}
          </div>
        </>
      )}
      <Typography.Text type="secondary">
        Grant Pro activates the plan immediately (no payment taken).
      </Typography.Text>
    </Card>
  );
}
