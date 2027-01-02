import React, { useEffect, useState } from "react";
import { Button, Spin, Tag, Typography } from "antd";
import { api } from "../api";
import type { ShowcaseJob } from "../types";
import { VIDEO_FILE_RE } from "./ui";

/**
 * Public showcase page for one shared job (/s/<id>). Anonymous by design:
 * the job's owner opted in via Gallery → Share. No studio shell.
 */
export default function ShowcaseView({ jobId }: { jobId: string }) {
  const [job, setJob] = useState<ShowcaseJob | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    api
      .publicJob(jobId)
      .then(setJob)
      .catch(() => setFailed(true));
  }, [jobId]);

  const video = job?.outputs.find((n) => VIDEO_FILE_RE.test(n));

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
            <Button href="/offering">Our offering</Button>
            <Button type="primary" href="/">
              Make your own — it&apos;s free
            </Button>
          </div>
        </div>

        {failed ? (
          <div className="showcase-empty">
            <Typography.Title level={3}>This video isn&apos;t public</Typography.Title>
            <Typography.Text type="secondary">
              The creator hasn&apos;t shared it (or it no longer exists).
            </Typography.Text>
          </div>
        ) : !job ? (
          <div className="showcase-empty">
            <Spin size="large" />
          </div>
        ) : (
          <>
            {video && (
              <video
                className="showcase-video"
                src={api.publicJobFileUrl(job.id, video)}
                poster={job.poster ? api.publicJobFileUrl(job.id, job.poster) : undefined}
                controls
                autoPlay
                muted
                loop
                playsInline
              />
            )}
            <Typography.Title level={2} style={{ marginTop: 20 }}>
              {job.prompt || "Untitled video"}
            </Typography.Title>
            <div className="showcase-meta">
              {(job.model_name || job.model_type) && (
                <Tag>{job.model_name || job.model_type}</Tag>
              )}
              {job.mode && <Tag>{job.mode}</Tag>}
              {job.resolution && <Tag>{job.resolution}</Tag>}
              <Typography.Text type="secondary">
                Made with Antwan · {new Date(job.created_at).toLocaleDateString()}
              </Typography.Text>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
