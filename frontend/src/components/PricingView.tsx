import React, { useEffect, useState } from "react";
import { Button, Typography } from "antd";
import { api } from "../api";
import type { PlanInfo } from "../types";

/**
 * Public pricing page (/pricing), fed by the same plan catalog the
 * billing system enforces (/api/billing/plans, anonymous).
 */
export default function PricingView() {
  const [plans, setPlans] = useState<PlanInfo[] | null>(null);

  useEffect(() => {
    api
      .plans()
      .then((d) => setPlans(d.plans))
      .catch(() => setPlans([]));
  }, []);

  return (
    <div className="showcase-shell">
      <div className="showcase-inner">
        <div className="showcase-head">
          <div className="login-brand">
            <span className="brand-mark studio-brand-mark">A</span>
            <div>
              <div className="studio-brand-name">Antwan</div>
              <div className="studio-brand-sub">AI video studio</div>
            </div>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <Button href="/showcase">Showcase</Button>
            <Button href="/offering">Offering</Button>
            <Button type="primary" href="/">
              Create a video
            </Button>
          </div>
        </div>

        <Typography.Title level={2} style={{ marginBottom: 4 }}>
          Pricing
        </Typography.Title>
        <Typography.Text type="secondary">
          No per-second credit meter. Counted in videos per day, plain and
          simple — and self-hosted installs run on your own GPU for free.
        </Typography.Text>

        <div className="pricing-grid">
          {(plans || []).map((p) => (
            <div key={p.key} className={`plan-card${p.key === "pro" ? " featured" : ""}`}>
              <Typography.Title level={4} style={{ marginTop: 0 }}>
                {p.label}
              </Typography.Title>
              <div className="plan-price">
                ${p.price_usd}
                <span className="plan-price-period">/month</span>
              </div>
              <ul className="plan-feats">
                <li>{p.jobs_per_day} video jobs per day</li>
                <li>{p.concurrent_jobs} concurrent job{p.concurrent_jobs === 1 ? "" : "s"}</li>
                <li>{p.oris_messages_per_day} Oris messages per day</li>
                <li>{p.key === "pro" ? "For regular creators" : "For trying things out"}</li>
              </ul>
              <Button type={p.key === "pro" ? "primary" : "default"} href="/" block>
                {p.price_usd === 0 ? "Start free" : `Get ${p.label}`}
              </Button>
            </div>
          ))}
        </div>
        {plans === null && <div className="showcase-empty">Loading plans…</div>}
      </div>
    </div>
  );
}
