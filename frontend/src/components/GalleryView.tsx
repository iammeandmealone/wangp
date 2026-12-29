import React, { useMemo, useState } from "react";
import { motion } from "framer-motion";
import { Button, Card, Col, Empty, Input, Modal, Row, Select, Space, Typography, message } from "antd";
import { CopyOutlined, DownloadOutlined, ExpandOutlined, SearchOutlined } from "@ant-design/icons";
import type { Job } from "../types";

interface GalleryItem {
  key: string;
  url: string;
  prompt: string;
  jobId: string;
}

interface GalleryViewProps {
  jobs?: Job[];
  onGoCreate?: () => void;
}

const { Paragraph } = Typography;

export default function GalleryView({ jobs = [], onGoCreate }: GalleryViewProps) {
  const [modeFilter, setModeFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [previewItem, setPreviewItem] = useState<GalleryItem | null>(null);

  const items = useMemo(() => {
    const q = search.trim().toLowerCase();
    const out: GalleryItem[] = [];
    for (const j of jobs) {
      if (j.status !== "completed") continue;
      if (modeFilter !== "all" && j.mode !== modeFilter) continue;
      if (q && !(j.prompt || "").toLowerCase().includes(q)) continue;
      // The jobs list exposes output basenames (output_names); files are served per job.
      for (const name of j.output_names || []) {
        const url = `/api/jobs/${j.id}/files/${encodeURIComponent(name)}`;
        if (!String(url).match(/\.(mp4|webm|mov)$/i)) continue;
        out.push({ key: `${j.id}-${name}`, url, prompt: j.prompt || "", jobId: j.id });
      }
    }
    return out;
  }, [jobs, modeFilter, search]);

  if (items.length === 0 && modeFilter === "all") {
    return (
      <Empty description="Completed videos will appear here" style={{ padding: "48px 0" }}>
        <Button type="primary" onClick={onGoCreate}>Create a video</Button>
      </Empty>
    );
  }

  return (
    <div className="wv-section-wrap">
      <div className="wv-toolbar">
        <Space wrap>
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
          <Input.Search
            allowClear
            placeholder="Search prompts…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ width: 220 }}
          />
          <span>{items.length} {items.length === 1 ? "video" : "videos"}</span>
        </Space>
        <Button icon={<DownloadOutlined />} href="/api/gallery/download-all" download="antwan-gallery.zip">
          Download all (ZIP)
        </Button>
      </div>
      <Row gutter={[16, 16]}>
        {items.map((item, idx) => (
          <Col xs={24} sm={12} lg={8} key={item.key}>
            <motion.div
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.18, delay: Math.min(idx * 0.03, 0.18) }}
            >
            <Card className="wv-gallery-card" bodyStyle={{ padding: 12 }}>
              <video src={item.url} controls preload="metadata" className="wv-video-preview" />
              <Paragraph ellipsis={{ rows: 2 }} style={{ margin: "8px 0" }}>
                {item.prompt || "Untitled video"}
              </Paragraph>
              <Space size="small" wrap>
                <Button size="small" icon={<ExpandOutlined />} onClick={() => setPreviewItem(item)}>
                  Preview
                </Button>
                <Button size="small" icon={<DownloadOutlined />} href={item.url} download>
                  Download
                </Button>
                <Button
                  size="small"
                  icon={<CopyOutlined />}
                  onClick={() => {
                    const abs = new URL(item.url, window.location.origin).href;
                    navigator.clipboard?.writeText(abs).then(() => message.success("Link copied"));
                  }}
                >
                  Copy link
                </Button>
              </Space>
            </Card>
            </motion.div>
          </Col>
        ))}
      </Row>

      <Modal
        open={Boolean(previewItem)}
        onCancel={() => setPreviewItem(null)}
        footer={null}
        width={820}
        title="Video preview"
        destroyOnClose
      >
        {previewItem && (
          <div>
            <video
              src={previewItem.url}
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
              <Button
                icon={<CopyOutlined />}
                onClick={() => {
                  const abs = new URL(previewItem.url, window.location.origin).href;
                  navigator.clipboard?.writeText(abs).then(() => message.success("Link copied"));
                }}
              >
                Copy link
              </Button>
            </Space>
          </div>
        )}
      </Modal>
    </div>
  );
}
