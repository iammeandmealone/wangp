import React, { useEffect, useState } from "react";
import { Button, Typography } from "antd";
import { api } from "../api";
import type { PlanInfo } from "../types";

/**
 * Public offering page (/offering): what Antwan itself offers. The video
 * models Antwan drives (Wan 2.2, MiniMax H3, LTX, ...) and WanGP itself
 * belong to their makers — this page presents the studio around them,
 * never the models as ours.
 */
const FEATURES: { title: string; body: string }[] = [
  {
    title: "Create",
    body: "Text-to-video and image-to-video with templates, reference inputs and per-shot control — a single clip or a planned series.",
  },
  {
    title: "Recreate & edit",
    body: "Restyle, extend, outpaint or re-perform an existing video from reference clips, images and poses, via WanGP's recreate engines.",
  },
  {
    title: "Oris, your agent",
    body: "Chat the video into being: Oris plans shots, picks settings and queues work on your GPU. Memory lives in the conversation — teach it, ask it, forget it there.",
  },
  {
    title: "Flow",
    body: "Chain generations into node graphs and run them on a schedule, so whole pipelines render while you are away.",
  },
  {
    title: "Your GPU, your keys",
    body: "Free on a Colab GPU by default, or on your own WanGP install — cli, api, or low-VRAM tela. Credentials stay on your server; we run no render farm.",
  },
  {
    title: "Private by default",
    body: "Your jobs and files are yours alone. Sharing is opt-in per video, and shared pages are the only public thing Antwan serves.",
  },
];

export default function OfferingView() {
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
            <Button href="/pricing">Pricing</Button>
            <Button type="primary" href="/">
              Create a video
            </Button>
          </div>
        </div>

        <Typography.Title level={2} style={{ marginBottom: 4 }}>
          Everything around the engine
        </Typography.Title>
        <Typography.Paragraph type="secondary" style={{ fontSize: 16, maxWidth: 640 }}>
          Antwan is the studio you actually work in: describe it, Oris plans
          it, the engines render it on a GPU you control, and you keep every
          file private unless you choose to share it.
        </Typography.Paragraph>

        <div className="offering-grid">
          {FEATURES.map((f) => (
            <div key={f.title} className="offering-card">
              <div className="offering-card-title">{f.title}</div>
              <div className="offering-card-body">{f.body}</div>
            </div>
          ))}
        </div>

        {plans && plans.length > 0 && (
          <div className="offering-pricing">
            <Typography.Text strong>
              {plans
                .map((p) => `${p.label}: $${p.price_usd}/mo · ${p.jobs_per_day} videos/day`)
                .join("   ·   ")}
            </Typography.Text>{" "}
            <a href="/pricing">See pricing →</a>
          </div>
        )}

        <div className="offering-attribution">
          <Typography.Text type="secondary">
            Honest credit: the rendering engines are WanGP and models by
            their makers (MiniMax, Wan, Lightricks, Kandinsky and others).
            They are not ours — Antwan drives them from one place, on
            hardware you choose, under their own licenses. What is ours is
            this studio: the planning, queueing, progress, gallery and
            sharing around them.
          </Typography.Text>
        </div>
      </div>
    </div>
  );
}
