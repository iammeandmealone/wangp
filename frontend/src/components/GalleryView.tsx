import React, { useMemo, useState } from "react";
import { motion } from "framer-motion";
import { Button, Card, Col, Modal, Row, Space, Typography } from "antd";
import { ShareAltOutlined, DownloadOutlined, ExpandOutlined } from "@ant-design/icons";
import { Images } from "lucide-react";

import { api } from "../api";
import { CopyButton, EmptyState, SkeletonCards, LazyVideo, ModeFilterSelect, PromptSearchInput, VIDEO_FILE_RE, useSessionState } from "./ui";
import type { Job } from "../types";

interface GalleryItem {
  key: string;
  url: string;
  prompt: string;
  jobId: string;
  isPublic: boolean;
  poster?: string;
}

interface GalleryViewProps {
  jobs?: Job[];
  loading?: boolean;
  onGoCreate?: () => void;
}

const { Paragraph } = Typography;

export default function GalleryView({ jobs = [], loading = false, onGoCreate }: GalleryViewProps) {
  // Filters survive navigating away and back (session storage).
  const [modeFilter, setModeFilter] = useSessionState("wangp:gallery:mode", "all");
  const [search, setSearch] = useSessionState("wangp:gallery:search", "");
  // Preview tracks the item key, resolved against the live items list
  // below: if the job/output disappears, the modal closes itself instead
  // of showing a dead video from a stale snapshot.
  const [previewKey, setPreviewKey] = useState<string | null>(null);
  const [sharingId, setSharingId] = useState<string | null>(null);
  const [shareOverrides, setShareOverrides] = useState<Record<string, boolean>>({});

  const items = useMemo(() => {
    const q = search.trim().toLowerCase();
    const out: GalleryItem[] = [];
    for (const j of jobs) {
      if (j.status !== "completed") continue;
      if (modeFilter !== "all" && j.mode !== modeFilter) continue;
      if (q && !(j.prompt || "").toLowerCase().includes(q)) continue;
      // The jobs list exposes output basenames (output_names); files are served per job.
      for (const name of j.output_names || []) {
        if (!VIDEO_FILE_RE.test(name)) continue;
        out.push({ key: `${j.id}-${name}`, url: api.jobOutputUrl(j.id, name), prompt: j.prompt || "", jobId: j.id, isPublic: Boolean(j.is_public), poster: j.posters && j.posters[name] ? api.jobOutputUrl(j.id, j.posters[name]) : undefined });
      }
    }
    return out;
  }, [jobs, modeFilter, search]);

  const previewItem = previewKey ? items.find((i) => i.key === previewKey) || null : null;

  const toggleShare = async (item: GalleryItem) => {
    const next = !(shareOverrides[item.jobId] ?? item.isPublic);
    setSharingId(item.jobId);
    try {
      await api.setJobShare(item.jobId, next);
      setShareOverrides((m) => ({ ...m, [item.jobId]: next }));
    } catch { /* the API layer toasts failures */ } finally {
      setSharingId(null);
    }
  };

  const hasCompleted = jobs.some(
    (j) => j.status === "completed" && (j.output_names || []).some((n) => VIDEO_FILE_RE.test(n)),
  );

  return (
    <div className="wv-section-wrap">
      <div className="wv-toolbar">
        <Space wrap>
          <ModeFilterSelect value={modeFilter} onChange={setModeFilter} />
          <PromptSearchInput value={search} onChange={setSearch} />
          <span className="wv-toolbar-count">{items.length} {items.length === 1 ? "video" : "videos"}</span>
        </Space>
        <Button icon={<DownloadOutlined />} href="/api/gallery/download-all" download="antwan-gallery.zip">
          Download all (ZIP)
        </Button>
      </div>
      {loading && jobs.length === 0 ? (
          <SkeletonCards count={6} media />
        ) : items.length === 0 ? (
        hasCompleted ? (
          <EmptyState icon={<Images size={32} />} description="No videos match your search or filters">
            <Button onClick={() => { setSearch(""); setModeFilter("all"); }}>Clear search &amp; filters</Button>
          </EmptyState>
        ) : (
          <EmptyState icon={<Images size={32} />} description="Completed videos will appear here">
            <Button type="primary" onClick={onGoCreate}>Create a video</Button>
          </EmptyState>
        )
      ) : (
      <Row gutter={[16, 16]}>
        {items.map((item, idx) => (
          <Col xs={24} sm={12} lg={8} key={item.key}>
            <motion.div
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.18, delay: Math.min(idx * 0.03, 0.18) }}
            >
            <Card className="wv-gallery-card" bodyStyle={{ padding: 12 }}>
              <LazyVideo src={item.url} className="wv-video-preview" poster={item.poster} />
              <Paragraph ellipsis={{ rows: 2 }} style={{ margin: "8px 0" }}>
                {item.prompt || "Untitled video"}
              </Paragraph>
              <Space size="small" wrap>
                <Button size="small" icon={<ExpandOutlined />} onClick={() => setPreviewKey(item.key)}>
                  Preview
                </Button>
                <Button size="small" icon={<DownloadOutlined />} href={item.url} download>
                  Download
                </Button>
                <Button
                  size="small"
                  icon={<ShareAltOutlined />}
                  type={(shareOverrides[item.jobId] ?? item.isPublic) ? "primary" : "default"}
                  loading={sharingId === item.jobId}
                  onClick={() => void toggleShare(item)}
                >
                  {(shareOverrides[item.jobId] ?? item.isPublic) ? "Shared" : "Share"}
                </Button>
                <CopyButton
                  text={new URL(item.url, window.location.origin).href}
                  label="Copy link"
                  successText="Link copied"
                />
              </Space>
            </Card>
            </motion.div>
          </Col>
        ))}
      </Row>
      )}

      <Modal
        open={Boolean(previewItem)}
        onCancel={() => setPreviewKey(null)}
        footer={null}
        width={820}
        title="Video preview"
        destroyOnClose
      >
        {previewItem && (
          <div>
            <video
              src={previewItem.url}
              poster={previewItem.poster}
              controls
              autoPlay
              className="wv-video-preview"
              style={{ marginBottom: 12 }}
            />
            <Paragraph>{previewItem.prompt || "Untitled video"}</Paragraph>
            <Space>
              <Button type="primary" icon={<DownloadOutlined />} href={previewItem.url} download>
                Download
              </Button>
              <CopyButton
                size="middle"
                text={new URL(previewItem.url, window.location.origin).href}
                label="Copy link"
                successText="Link copied"
              />
            </Space>
          </div>
        )}
      </Modal>
    </div>
  );
}
