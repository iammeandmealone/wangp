import React, { useMemo, useState } from "react";
import { Button, Card, Col, Empty, Row, Select, Space, Typography, message } from "antd";
import { CopyOutlined, DownloadOutlined } from "@ant-design/icons";

const { Paragraph } = Typography;

export default function GalleryView({ jobs = [], onGoCreate }) {
  const [modeFilter, setModeFilter] = useState("all");

  const items = useMemo(() => {
    const out = [];
    for (const j of jobs) {
      if (j.status !== "completed") continue;
      if (modeFilter !== "all" && j.mode !== modeFilter) continue;
      for (const f of j.outputs || []) {
        const url = f.url || `/api/jobs/${j.id}/files/${f.filename}`;
        if (!String(url).match(/\.(mp4|webm|mov)$/i)) continue;
        out.push({ key: `${j.id}-${f.filename || url}`, url, prompt: j.prompt || "", jobId: j.id });
      }
    }
    return out;
  }, [jobs, modeFilter]);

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
            onChange={setModeFilter}
            style={{ width: 150 }}
            options={[
              { value: "all", label: "All modes" },
              { value: "text_to_video", label: "Text → Video" },
              { value: "image_to_video", label: "Image → Video" },
              { value: "video_recreate", label: "Recreate" },
            ]}
          />
          <span>{items.length} {items.length === 1 ? "video" : "videos"}</span>
        </Space>
        <Button icon={<DownloadOutlined />} href="/api/gallery/download-all" download="antwan-gallery.zip">
          Download all (ZIP)
        </Button>
      </div>
      <Row gutter={[16, 16]}>
        {items.map((item) => (
          <Col xs={24} sm={12} lg={8} key={item.key}>
            <Card className="wv-gallery-card" bodyStyle={{ padding: 12 }}>
              <video src={item.url} controls preload="metadata" className="wv-video-preview" />
              <Paragraph ellipsis={{ rows: 2 }} style={{ margin: "8px 0" }}>
                {item.prompt || "Untitled video"}
              </Paragraph>
              <Space size="small">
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
          </Col>
        ))}
      </Row>
    </div>
  );
}
