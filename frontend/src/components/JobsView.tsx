import React, { useMemo, useRef, useState } from "react";
import {
  Button, Card, Col, Popconfirm, Progress, Row,
  Select, Space, Typography,
} from "antd";
import {
  DeleteOutlined, DownloadOutlined, ReloadOutlined, StopOutlined,
} from "@ant-design/icons";
import { ListVideo } from "lucide-react";

import { api } from "../api";
import {
  CopyButton, EmptyState, SkeletonCards, JOB_STATUS_OPTIONS, JobStatusTag, LazyVideo,
  ModeFilterSelect, PromptSearchInput, VIDEO_FILE_RE, modeLabel, useSessionState,
} from "./ui";
import type { Job } from "../types";

const { Text, Paragraph } = Typography;

interface JobsViewProps {
  jobs?: Job[];
  loading?: boolean;
  onRefresh?: () => void;
  onCancel?: (id: string) => void | Promise<void>;
  onRetry?: (id: string) => void | Promise<void>;
  onDelete?: (id: string) => void | Promise<void>;
  onReuse?: (job: Job) => void;
  onGoCreate?: () => void;
}

export default function JobsView({
  jobs = [],
  loading = false,
  onRefresh,
  onCancel,
  onRetry,
  onDelete,
  onReuse,
  onGoCreate,
}: JobsViewProps) {
  // Filters/sort/search survive navigating away and back (session storage).
  const [statusFilter, setStatusFilter] = useSessionState("wangp:jobs:status", "all");
  const [modeFilter, setModeFilter] = useSessionState("wangp:jobs:mode", "all");
  const [sortBy, setSortBy] = useSessionState("wangp:jobs:sort", "newest");
  const [search, setSearch] = useSessionState("wangp:jobs:search", "");
  // In-flight actions per job ("<id>:<action>"): the API layer never
  // retries writes, so buttons must not double-fire. A set, not a single
  // slot: with one slot, acting on a second job erased the first job's
  // busy state and re-enabled its buttons mid-flight.
  const [busyActions, setBusyActions] = useState<ReadonlySet<string>>(new Set());
  const busyRef = useRef<Set<string>>(new Set());
  const runAction = async (id: string, action: string, fn?: (id: string) => void | Promise<void>) => {
    const key = `${id}:${action}`;
    if (busyRef.current.has(key)) return;
    busyRef.current.add(key);
    setBusyActions(new Set(busyRef.current));
    try {
      await fn?.(id);
    } finally {
      busyRef.current.delete(key);
      setBusyActions(new Set(busyRef.current));
    }
  };
  const isBusy = (id: string) => [...busyActions].some((k) => k.startsWith(`${id}:`));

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
            options={[{ value: "all", label: `All (${jobs.length})` }, ...JOB_STATUS_OPTIONS]}
          />
          <ModeFilterSelect value={modeFilter} onChange={setModeFilter} />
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
          <PromptSearchInput value={search} onChange={setSearch} />
        </Space>
        <Button icon={<ReloadOutlined />} onClick={() => onRefresh?.()}>Refresh</Button>
      </div>

      {loading && jobs.length === 0 ? (
        <SkeletonCards count={4} />
      ) : filtered.length === 0 ? (
        <EmptyState icon={<ListVideo size={32} />} description={jobs.length === 0 ? "No videos yet" : "No jobs match your filter"}>
          {jobs.length === 0 ? (
            <Button type="primary" onClick={() => onGoCreate?.()}>Create your first video</Button>
          ) : (
            <Button onClick={() => { setStatusFilter("all"); setModeFilter("all"); setSearch(""); }}>Clear filters</Button>
          )}
        </EmptyState>
      ) : (
        <Row gutter={[16, 16]}>
          {filtered.map((job) => {
            // The jobs list exposes output basenames (output_names); files are served per job.
            const firstName = (job.output_names || []).find((n) => VIDEO_FILE_RE.test(n));
            const firstVideo = firstName ? { url: api.jobOutputUrl(job.id, firstName) } : null;
            return (
              <Col xs={24} md={12} key={job.id}>
                <Card className="wv-job-card" size="small">
                  <div className="wv-job-head">
                    <Space size="small" wrap>
                      <JobStatusTag status={job.status} />
                      <Text type="secondary">{modeLabel(job.mode)}</Text>
                    </Space>
                    <Text type="secondary" style={{ fontSize: 12 }}>#{String(job.id).slice(0, 8)}</Text>
                  </div>

                  <Paragraph ellipsis={{ rows: 2 }} style={{ margin: "8px 0 10px" }}>
                    {job.prompt || "(no prompt)"}
                  </Paragraph>

                  {(job.status === "running" || job.status === "queued") && (
                    <>
                      <Progress
                        percent={Math.min(100, Math.max(0, Math.round(Number(job.progress) || 0)))}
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
                    <LazyVideo src={firstVideo.url} className="wv-video-preview" />
                  )}

                  <Space wrap size="small" style={{ marginTop: 10 }}>
                    {onReuse && (
                      <Button size="small" onClick={() => onReuse(job)}>Reuse</Button>
                    )}
                    {job.prompt && (
                      <CopyButton text={job.prompt} label="Copy" successText="Prompt copied" />
                    )}
                    {(job.status === "queued" || job.status === "running") && (
                      <Button
                        size="small"
                        icon={<StopOutlined />}
                        loading={busyActions.has(`${job.id}:cancel`)}
                        disabled={isBusy(job.id)}
                        onClick={() => void runAction(job.id, "cancel", onCancel)}
                      >
                        Cancel
                      </Button>
                    )}
                    {(job.status === "failed" || job.status === "cancelled") && (
                      <Button
                        size="small"
                        icon={<ReloadOutlined />}
                        loading={busyActions.has(`${job.id}:retry`)}
                        disabled={isBusy(job.id)}
                        onClick={() => void runAction(job.id, "retry", onRetry)}
                      >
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
                    <Popconfirm title="Delete this job?" onConfirm={() => runAction(job.id, "delete", onDelete)}>
                      <Button size="small" danger icon={<DeleteOutlined />} disabled={isBusy(job.id)} loading={busyActions.has(`${job.id}:delete`)}>Delete</Button>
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
