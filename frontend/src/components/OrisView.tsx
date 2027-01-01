import React, { useEffect, useRef, useState } from "react";
import {
  Alert, Button, Col, Empty, Input, Popconfirm, Row, Segmented, Space, Tag, Typography, Upload, message,
} from "antd";
import {
  DeleteOutlined, DownloadOutlined, PaperClipOutlined, PlusOutlined, SendOutlined, StopOutlined,
} from "@ant-design/icons";
import { Bot, MessagesSquare } from "lucide-react";

import { api, authHeaders } from "../api";
import type { Job, OrisMessage, OrisSession } from "../types";

const { Text } = Typography;

interface OrisViewProps {
  sessions?: OrisSession[];
  sessionsLoading?: boolean;
  sessionId?: string | null;
  onSelectSession?: (id: string) => void;
  onNewSession?: () => void | Promise<void>;
  onDeleteSession?: () => void | Promise<void>;
  messages?: OrisMessage[];
  sending?: boolean;
  error?: string;
  onSend?: (text: string, profile: string, files: File[]) => void;
  onStop?: () => void;
  onUsePrompt?: (text: string) => void;
  jobs?: Job[];
  compact?: boolean;
  // Composer state is owned by the store (keyed by session) so a draft
  // survives navigation and full-page/copilot switches; this view is pure.
  input: string;
  onInputChange: (v: string) => void;
  profile: string;
  onProfileChange: (v: string) => void;
  files: File[];
  onAddFiles: (incoming: File[]) => number;
  onRemoveFile: (index: number) => void;
  onClearDraft: () => void;
}

/** A completed job that has at least one output file (listed by output_names). */
const hasOutput = (j: Job) => j.status === "completed" && (j.output_names || []).length > 0;

const STARTERS = [
  "What Antwan presets do you have?",
  "Make a 5-second video of a cat walking on the moon",
  "Plan a 3-shot storyboard for a coffee brand ad",
  "Check my latest job status",
];

export default function OrisView({
  sessions = [],
  sessionsLoading = false,
  sessionId,
  onSelectSession,
  onNewSession,
  onDeleteSession,
  messages = [],
  sending,
  error,
  onSend,
  onStop,
  onUsePrompt,
  jobs = [],
  compact = false,
  input,
  onInputChange,
  profile,
  onProfileChange,
  files,
  onAddFiles,
  onRemoveFile,
  onClearDraft,
}: OrisViewProps) {
  // Session actions are async writes: guard re-entry so a double-click
  // can't create two chats or delete twice (second delete would 404).
  const [sessionBusy, setSessionBusy] = useState<string | null>(null);
  // Follow the conversation while it streams, but never yank the scroll
  // from someone reading older messages: stickiness turns off once they
  // scroll up, back on near the bottom (or when they send, or switch chat).
  const chatBoxRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  useEffect(() => {
    const el = chatBoxRef.current;
    if (el && stickToBottomRef.current) el.scrollTop = el.scrollHeight;
  }, [messages]);
  useEffect(() => { stickToBottomRef.current = true; }, [sessionId]);
  const onChatScroll = () => {
    const el = chatBoxRef.current;
    if (!el) return;
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };
  const runSessionAction = async (key: string, fn?: () => void | Promise<void>) => {
    if (sessionBusy || !fn) return;
    setSessionBusy(key);
    try {
      await fn();
    } finally {
      setSessionBusy(null);
    }
  };

  const handleSend = () => {
    const text = input.trim();
    if (!text) return;
    stickToBottomRef.current = true;  // my own message: jump to it
    onSend?.(text, profile, files);
    onClearDraft();
  };

  const handleExport = () => {
    if (messages.length === 0) return;
    const md = messages
      .map((m) => `### ${m.role === "user" ? "You" : "Oris"}\n\n${m.content || ""}`)
      .join("\n\n---\n\n");
    const blob = new Blob([md], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `oris-chat-${sessionId || "transcript"}.md`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    // Revoking synchronously can cancel the download before it starts in
    // some browsers; give it a moment, then release the blob.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const handleAttachLatest = async () => {
    const latest = jobs.find(hasOutput);
    if (!latest) {
      message.info("No completed outputs yet");
      return;
    }
    const base = (latest.output_names || [])[0] || "";
    const url = api.jobOutputUrl(latest.id, base);
    const name = base || `output-${String(latest.id).slice(0, 8)}.mp4`;
    try {
      const res = await fetch(url, { headers: authHeaders() });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const added = onAddFiles([new File([blob], name, { type: blob.type || "video/mp4" })]);
      if (added > 0) message.success(`Attached ${name}`);  // store explains refusals
    } catch (err) {
      message.error(`Could not attach latest output: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  return (
    <div className="wv-section-wrap">
      <Row gutter={[16, 16]}>
        {!compact && (
        <Col xs={24} lg={6}>
          <Space style={{ marginBottom: 10 }}>
            <Button
              icon={<PlusOutlined />}
              loading={sessionBusy === "new"}
              disabled={sessionBusy !== null}
              onClick={() => void runSessionAction("new", onNewSession)}
            >
              New chat
            </Button>
            <Popconfirm
              title="Delete this chat?"
              description="Its messages will be permanently deleted."
              okText="Delete"
              okButtonProps={{ danger: true }}
              cancelText="Keep"
              onConfirm={() => runSessionAction("delete", onDeleteSession)}
            >
              <Button
                danger
                icon={<DeleteOutlined />}
                loading={sessionBusy === "delete"}
                disabled={!sessionId || sessionBusy !== null}
              >
                Delete
              </Button>
            </Popconfirm>
          </Space>
          <div className="wv-session-list">
            {sessions.length === 0 ? (
              <Empty description={sessionsLoading ? "Loading chats…" : "No chats yet"} image={<div className="empty-illo"><MessagesSquare size={32} /></div>} />
            ) : (
              sessions.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className={`wv-session-item ${s.id === sessionId ? "active" : ""}`}
                  onClick={() => onSelectSession?.(s.id)}
                >
                  {s.title || "Untitled chat"}
                </button>
              ))
            )}
          </div>
        </Col>
        )}

        <Col xs={24} lg={compact ? 24 : 18}>
          {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 10 }} />}
          <div className="wv-chat-box" ref={chatBoxRef} onScroll={onChatScroll}>
            {messages.length === 0 ? (
              <div className="wv-chat-empty">
                <div className="empty-illo">
                  <Bot size={30} />
                </div>
                <Text strong style={{ fontSize: 16 }}>Hi, I&apos;m Oris</Text>
                <Text type="secondary" style={{ display: "block", marginTop: 4, marginBottom: 14 }}>
                  Ask me to plan shots, generate videos, or check your queue.
                </Text>
                <Space wrap style={{ justifyContent: "center" }}>
                  {STARTERS.map((s) => (
                    <Button key={s} size="small" onClick={() => onInputChange(s)}>{s}</Button>
                  ))}
                </Space>
              </div>
            ) : (
              messages.map((m, i) => (
                <div key={m.id || i} className={`wv-msg wv-msg-${m.role}`}>
                  <div className="wv-msg-role">{m.role === "user" ? "You" : "Oris"}</div>
                  <div className="wv-msg-body">{m.content}</div>
                  {m.role === "assistant" && m.content && onUsePrompt && (
                    <Button
                      size="small"
                      type="link"
                      style={{ paddingLeft: 0, marginTop: 2 }}
                      onClick={() => onUsePrompt(m.content)}
                    >
                      Use in Create →
                    </Button>
                  )}
                </div>
              ))
            )}
          </div>

          <div className="wv-chat-composer">
            {files.length > 0 && (
              <Space wrap size="small" style={{ marginBottom: 8 }}>
                {files.map((f, i) => (
                  <Tag
                    key={`${f.name}-${i}`}
                    closable
                    onClose={() => onRemoveFile(i)}
                  >
                    {f.name}
                  </Tag>
                ))}
              </Space>
            )}
            <Space wrap style={{ marginBottom: 8 }}>
              <Segmented
                size="small"
                value={profile}
                onChange={(v) => onProfileChange(String(v))}
                options={[
                  { label: "Chat", value: "general" },
                  { label: "Read-only", value: "media" },
                  { label: "Creator", value: "creator" },
                ]}
              />
              {jobs.some(hasOutput) && (
                <Button size="small" icon={<PaperClipOutlined />} onClick={handleAttachLatest}>
                  Attach latest
                </Button>
              )}
              {messages.length > 0 && (
                <Button size="small" icon={<DownloadOutlined />} onClick={handleExport}>
                  Export
                </Button>
              )}
            </Space>
            <Space.Compact style={{ width: "100%" }}>
              <Upload
                multiple
                accept="video/*,image/*,audio/*"
                showUploadList={false}
                beforeUpload={(file: File) => {
                  onAddFiles([file]);
                  return false;
                }}
              >
                <Button size="large" icon={<PaperClipOutlined />} aria-label="Attach media" />
              </Upload>
              <Input
                size="large"
                value={input}
                onChange={(e) => onInputChange(e.target.value)}
                onPressEnter={handleSend}
                onPaste={(e) => {
                  const pasted: File[] = Array.from(e.clipboardData?.files || []);
                  if (pasted.length > 0) onAddFiles(pasted);
                }}
                placeholder="Ask Oris to create a video or check a job…"
              />
              {sending ? (
                <Button size="large" danger icon={<StopOutlined />} onClick={() => onStop?.()}>Stop</Button>
              ) : (
                <Button size="large" type="primary" icon={<SendOutlined />} onClick={handleSend}>Send</Button>
              )}
            </Space.Compact>
          </div>
        </Col>
      </Row>
    </div>
  );
}
