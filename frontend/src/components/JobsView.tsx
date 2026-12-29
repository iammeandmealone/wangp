import React, { useMemo, useState } from "react";
import {
  Button, Card, Col, Empty, Input, Popconfirm, Progress, Row,
  Select, Space, Tag, Typography, message,
} from "antd";
import {
  CopyOutlined, DeleteOutlined, DownloadOutlined, ReloadOutlined, StopOutlined,
} from "@ant-design/icons";

import type { Job } from "../types";

const { Text, Paragraph } = Typography;

const STATUS_COLOR: Record<string, string> = {
  queued: "default",
  running: "processing",
  completed: "success",
  failed: "error",
  cancelled: "warning",
};

const MODE_LABEL: Record<string, string> = {
  text_to_video: "Text → Video",
  image_to_video: "Image → Video",
  video_recreate: "Recreate",
};

interface JobsViewProps {
  jobs?: Job[];
  onRefresh?: () => void;
  onCancel?: (id: string) => void;
  onRetry?: (id: string) => void;
  onDelete?: (id: string) => void;
  onReuse?: (job: Job) => void;
  onGoCreate?: () => void;
}

const VIDEO_EXT = /\.(mp4|webm|mov)$/i;

export default function JobsView({
  jobs = [],
  onRefresh,
  onCancel,
  onRetry,
  onDelete,
  onReuse,
  onGoCreate,
}: JobsViewProps) {
  const [statusFilter, setStatusFilter] = useState("all");
  const [modeFilter, setModeFilter] = useState("all");
  const [sortBy, setSortBy] = useState("newest");
  const [search, setSearch] = useState("");

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = jobs.filter((j) => {
      if (statusFilter !== "all" && j.status !== statusFilter) return false;
      if (modeFilter !== "all" && j.mode !== modeFilter) return false;
      if (q && !(j.prompt || "").toLowerCase().includes(q) && !String(j.id).toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
    if (sortBy === "oldest") return [...list].reverse();
    if (sortBy === "status") return [...list].sort((a, b) => String(a.status).localeCompare(String(b.status)));
    return list;
  }, [jobs, statusFilter, modeFilter, sortBy, search]);

  return (
    <div className="wv-section-wrap">
      <div className="wv-toolbar">
        <Space wrap>
          <Select
            value={statusFilter}
            onChange={(v: string) => setStatusFilter(v)}
            style={{ width: 150 }}
            options={[
              { value: "all", label: `All (${jobs.length})` },
              { value: "queued", label: "Queued" },
              { value: "running", label: "Running" },
              { value: "completed", label: "Completed" },
              { value: "failed", label: "Failed" },
              { value: "cancelled", label: "Cancelled" },
            ]}
          />
          <Select
            value={modeFilter}
            onChange={(v: string) => setModeFilter(v)}
            style={{ width: 150 }}
            options={[
              { value: "all", label: "All modes" },
              { value: "text_to_video", label: "Text → Video" },
              { value: "image_to_video", label: "Image → Video" },
              { value: "video_recreate", label: "Recreate" },
            ]}
          />
          <Select
            value={sortBy}
            onChange={(v: string) => setSortBy(v)}
            style={{ width: 120 }}
            options={[
              { value: "newest", label: "Newest" },
              { value: "oldest", label: "Oldest" },
              { value: "status", label: "Status" },
            ]}
          />
          <Input.Search
            allowClear
            placeholder="Search prompts…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ width: 220 }}
          />
        </Space>
        <Button icon={<ReloadOutlined />} onClick={() => onRefresh?.()}>Refresh</Button>
      </div>

      {filtered.length === 0 ? (
        <Empty
          description={jobs.length === 0 ? "No videos yet" : "No jobs match your filter"}
          style={{ padding: "48px 0" }}
        >
          {jobs.length === 0 && (
            <Button type="primary" onClick={() => onGoCreate?.()}>Create your first video</Button>
          )}
        </Empty>
      ) : (
        <Row gutter={[16, 16]}>
          {filtered.map((job) => {
            // The jobs list exposes output basenames (output_names); files are served per job.
            const firstName = (job.output_names || []).find((n) => VIDEO_EXT.test(n));
            const firstVideo = firstName
              ? { url: `/api/jobs/${job.id}/files/${encodeURIComponent(firstName)}` }
              : null;
            return (
              <Col xs={24} md={12} key={job.id}>
                <Card className="wv-job-card" size="small">
                  <div className="wv-job-head">
                    <Space size="small" wrap>
                      <Tag color={STATUS_COLOR[job.status] || "default"}>{job.status}</Tag>
                      <Text type="secondary">{MODE_LABEL[job.mode] || job.mode}</Text>
                    </Space>
                    <Text type="secondary" style={{ fontSize: 12 }}>#{String(job.id).slice(0, 8)}</Text>
                  </div>

                  <Paragraph ellipsis={{ rows: 2 }} style={{ margin: "8px 0 10px" }}>
                    {job.prompt || "(no prompt)"}
                  </Paragraph>

                  {(job.status === "running" || job.status === "queued") && (
                    <>
                      <Progress
                        percent={Math.round(job.progress || 0)}
                        size="small"
                        status={job.status === "queued" ? "normal" : "active"}
                        style={{ marginBottom: 4 }}
                      />
                      <Text
                        type="secondary"
                        className="wv-job-stage"
                        style={{ display: "block", fontSize: 12, marginBottom: 10 }}
                      >
                        {job.stage || (job.status === "queued" ? "Waiting in queue" : "Working…")}
                      </Text>
                    </>
                  )}

                  {job.error && (
                    <Text type="danger" style={{ display: "block", fontSize: 12, marginBottom: 8 }}>
                      {job.error}
                    </Text>
                  )}

                  {firstVideo && (
                    <video
                      src={firstVideo.url}
                      controls
                      preload="metadata"
                      className="wv-video-preview"
                    />
                  )}

                  <Space wrap size="small" style={{ marginTop: 10 }}>
                    {onReuse && (
                      <Button size="small" onClick={() => onReuse(job)}>Reuse</Button>
                    )}
                    {job.prompt && (
                      <Button
                        size="small"
                        icon={<CopyOutlined />}
                        onClick={() => navigator.clipboard?.writeText(job.prompt).then(() => message.success("Prompt copied"))}
                      >
                        Copy
                      </Button>
                    )}
                    {(job.status === "queued" || job.status === "running") && (
                      <Button size="small" icon={<StopOutlined />} onClick={() => onCancel?.(job.id)}>
                        Cancel
                      </Button>
                    )}
                    {(job.status === "failed" || job.status === "cancelled") && (
                      <Button size="small" icon={<ReloadOutlined />} onClick={() => onRetry?.(job.id)}>
                        Retry
                      </Button>
                    )}
                    {firstVideo && (
                      <Button
                        size="small"
                        icon={<DownloadOutlined />}
                        href={firstVideo.url}
                        download
                      >
                        MP4
                      </Button>
                    )}
                    <Popconfirm title="Delete this job?" onConfirm={() => onDelete?.(job.id)}>
                      <Button size="small" danger icon={<DeleteOutlined />}>Delete</Button>
                    </Popconfirm>
                  </Space>
                </Card>
              </Col>
            );
          })}
        </Row>
      )}
    </div>
  );
}
