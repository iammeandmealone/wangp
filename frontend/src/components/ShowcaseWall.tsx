import React, { useEffect, useState } from "react";
import { Button, Tag, Typography } from "antd";
import { api } from "../api";
import type { ShowcaseJob } from "../types";
import { VIDEO_FILE_RE } from "./ui";

/**
 * Public showcase wall (/showcase): recent shared, finished creations.
 * The discovery surface — every card links to its /s/<id> page.
 */
export default function ShowcaseWall() {
  const [jobs, setJobs] = useState<ShowcaseJob[] | null>(null);

  useEffect(() => {
    api
      .publicJobs(24)
      .then((d) => setJobs(d.jobs))
      .catch(() => setJobs([]));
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
            <Button href="/offering">Offering</Button>
            <Button href="/pricing">Pricing</Button>
            <Button type="primary" href="/">
              Create a video
            </Button>
          </div>
        </div>

        <Typography.Title level={2} style={{ marginBottom: 4 }}>
          Made with Antwan
        </Typography.Title>
        <Typography.Text type="secondary">
          Fresh creations from the community — hover to preview.
        </Typography.Text>

        {jobs === null ? (
          <div className="showcase-empty">Loading showcase…</div>
        ) : jobs.length === 0 ? (
          <div className="showcase-empty">
            <Typography.Title level={3}>Nothing public yet</Typography.Title>
            <Typography.Text type="secondary">
              Be the first to share a creation — open the studio, finish a
              video, and hit Share in the Gallery.
            </Typography.Text>
          </div>
        ) : (
          <div className="showcase-wall-grid">
            {jobs.map((j) => {
              const video = j.outputs.find((n) => VIDEO_FILE_RE.test(n));
              return (
                <a key={j.id} className="showcase-wall-card" href={api.publicJobUrl(j.id)}>
                  {video && (
                    <video
                      src={api.publicJobFileUrl(j.id, video)}
                      poster={j.poster ? api.publicJobFileUrl(j.id, j.poster) : undefined}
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
                    <div style={{ display: "flex", gap: 6, marginTop: 6, flexWrap: "wrap" }}>
                      {(j.model_name || j.model_type) && <Tag>{j.model_name || j.model_type}</Tag>}
                      <Tag>{j.mode}</Tag>
                    </div>
                  </div>
                </a>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
