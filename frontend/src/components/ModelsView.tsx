import React, { useEffect, useState } from "react";
import { Button, Tag, Typography } from "antd";
import { api } from "../api";
import type { ModelInfo } from "../types";
import { MODE_LABELS } from "./ui";

/**
 * Public model directory (/models): every model in the Antwan catalog,
 * grouped by generation mode. Fed by the anonymous /api/models catalog.
 * Catalog names read "Friendly title — what it does"; cards show both.
 */
export default function ModelsView() {
  const [models, setModels] = useState<ModelInfo[] | null>(null);

  useEffect(() => {
    api
      .models()
      .then((d) => setModels(Array.isArray(d) ? d : d.models || []))
      .catch(() => setModels([]));
  }, []);

  const groups: { mode: string; label: string }[] = [
    { mode: "text_to_video", label: MODE_LABELS.text_to_video },
    { mode: "image_to_video", label: MODE_LABELS.image_to_video },
    { mode: "video_recreate", label: MODE_LABELS.video_recreate },
  ];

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
          Models
        </Typography.Title>
        <Typography.Text type="secondary">
          Every model Antwan can run — on a Colab GPU by default, your own
          GPU locally, or MiniMax H3 low-VRAM streaming via tela. Free to
          try; counted in videos per day, never per-second credits.
        </Typography.Text>

        {models === null ? (
          <div className="showcase-empty">Loading models…</div>
        ) : (
          groups.map((g) => {
            const inGroup = (models || []).filter((m) => m.mode === g.mode);
            if (!inGroup.length) return null;
            return (
              <div key={g.mode}>
                <Typography.Title level={4} style={{ marginTop: 26, marginBottom: 10 }}>
                  {g.label}
                </Typography.Title>
                <div className="models-grid">
                  {inGroup.map((m) => {
                    const [title, blurb] = String(m.name || m.model_type || "").split(" — ");
                    return (
                      <a
                        key={m.model_type}
                        className="model-card"
                        href={api.modelUrl(String(m.model_type))}
                      >
                        <div className="model-card-title">{title}</div>
                        {blurb && <div className="model-card-blurb">{blurb}</div>}
                        <div style={{ display: "flex", gap: 6, marginTop: 10, flexWrap: "wrap" }}>
                          <Tag>{g.label}</Tag>
                          <Tag className="model-id-tag">{m.model_type}</Tag>
                        </div>
                      </a>
                    );
                  })}
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
