import React, { useEffect, useState } from "react";
import { Button, Tag, Typography } from "antd";
import { api } from "../api";
import type { ModelInfo, ShowcaseJob } from "../types";
import { VIDEO_FILE_RE, modeLabel } from "./ui";

/**
 * Public landing page for one catalog model (/models/<model_type>):
 * what it does, its id, and community examples made with it (shared,
 * finished jobs filtered by model). Unknown ids get a friendly 404 view.
 */
export default function ModelView({ modelType }: { modelType: string }) {
  const [model, setModel] = useState<ModelInfo | null | undefined>(undefined);
  const [examples, setExamples] = useState<ShowcaseJob[] | null>(null);

  useEffect(() => {
    api
      .models()
      .then((d) => {
        const list = Array.isArray(d) ? d : d.models || [];
        setModel(list.find((m) => m.model_type === modelType) || null);
      })
      .catch(() => setModel(null));
    api
      .publicJobs(12, modelType)
      .then((d) => setExamples(d.jobs))
      .catch(() => setExamples([]));
  }, [modelType]);

  const [title, blurb] = String(model?.name || modelType).split(" — ");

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
            <Button href="/models">All models</Button>
            <Button href="/showcase">Showcase</Button>
            <Button type="primary" href="/">
              Make your own — it&apos;s free
            </Button>
          </div>
        </div>

        {model === undefined ? (
          <div className="showcase-empty">Loading model…</div>
        ) : model === null ? (
          <div className="showcase-empty">
            <Typography.Title level={3}>Model not found</Typography.Title>
            <Typography.Text type="secondary">
              <span className="model-id-tag">{modelType}</span> isn&apos;t in the
              current Antwan catalog.
            </Typography.Text>
            <div style={{ marginTop: 16 }}>
              <Button type="primary" href="/models">
                Browse all models
              </Button>
            </div>
          </div>
        ) : (
          <>
            <Typography.Title level={2} style={{ marginBottom: 4 }}>
              {title}
            </Typography.Title>
            {blurb && (
              <Typography.Paragraph type="secondary" style={{ fontSize: 16 }}>
                {blurb}
              </Typography.Paragraph>
            )}
            <div className="showcase-meta">
              {model.mode && <Tag>{modeLabel(model.mode)}</Tag>}
              <Tag className="model-id-tag">{model.model_type}</Tag>
            </div>

            <Typography.Title level={4} style={{ marginTop: 30, marginBottom: 10 }}>
              Made with {title}
            </Typography.Title>
            {examples === null ? (
              <div className="showcase-empty">Loading examples…</div>
            ) : examples.length === 0 ? (
              <div className="showcase-empty">
                <Typography.Text type="secondary">
                  No public examples yet — create one and share it from the
                  Gallery to appear here.
                </Typography.Text>
              </div>
            ) : (
              <div className="showcase-wall-grid">
                {examples.map((j) => {
                  const video = j.outputs.find((n) => VIDEO_FILE_RE.test(n));
                  return (
                    <a key={j.id} className="showcase-wall-card" href={api.publicJobUrl(j.id)}>
                      {video && (
                        <video
                          src={api.publicJobFileUrl(j.id, video)}
                          muted
                          loop
                          playsInline
                          preload="metadata"
                          onMouseEnter={(e) => {
                            void (e.currentTarget as HTMLVideoElement).play().catch(() => {});
                          }}
                          onMouseLeave={(e) => (e.currentTarget as HTMLVideoElement).pause()}
                        />
                      )}
                      <div className="showcase-wall-meta">
                        <div className="showcase-wall-prompt">{j.prompt || "Untitled video"}</div>
                      </div>
                    </a>
                  );
                })}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
