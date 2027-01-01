import React, { useEffect, useState } from "react";
import {
  Alert, App as AntApp, AutoComplete, Button, Col, Collapse, Form, Input, InputNumber,
  Popconfirm, Popover, Row, Segmented, Select, Space, Tag, Typography, Upload,
} from "antd";
import {
  CloudUploadOutlined, DeleteOutlined, ExperimentOutlined, FolderOpenOutlined,
  ReloadOutlined, SaveOutlined, SendOutlined,
} from "@ant-design/icons";
import { COLAB_NOTEBOOK_URL } from "../constants";
import { usePromptLibrary } from "../store/usePromptLibrary";
import type { WangpResult } from "../store/useAntwanCore";
import type { Credentials, Health, Job, ModelInfo, Preset } from "../types";

const { Text } = Typography;

import { MODE_OPTIONS } from "./ui";
export { MODE_OPTIONS };

export const MODE_HELP: Record<string, string> = {
  text_to_video: "Describe a scene in words and generate a new video.",
  image_to_video: "Animate a starting image with your prompt.",
  video_recreate: "Keep the motion and camera from a reference video, restyle the look.",
};

// One definition for the whole UI (frontend/src/constants.ts).
const COLAB_URL = COLAB_NOTEBOOK_URL;

interface MediaDropSlotProps {
  file: File | null;
  onChange: (f: File | null) => void;
  label: string;
  accept: string;
}

function MediaDropSlot({ file, onChange, label, accept }: MediaDropSlotProps) {
  return (
    <div className="wv-media-slot">
      {file ? (
        <Space>
          <Tag>{file.name}</Tag>
          <Button type="text" size="small" danger icon={<DeleteOutlined />} onClick={() => onChange(null)}>
            Remove
          </Button>
        </Space>
      ) : (
        <Upload.Dragger
          accept={accept}
          showUploadList={false}
          beforeUpload={(f: File) => {
            onChange(f);
            return false;
          }}
        >
          <Space size="small">
            <CloudUploadOutlined />
            <span>{label} — click or drop</span>
          </Space>
        </Upload.Dragger>
      )}
    </div>
  );
}

interface CreateViewProps {
  health: Health | null;
  credStatus: Credentials | null;
  models?: ModelInfo[];
  presets?: Preset[];
  templates?: Preset[];
  onGoSetup?: () => void;
  onSubmit?: (fd: FormData) => void;
  onValidate?: (fd: FormData) => void;
  submitting?: boolean;
  validating?: boolean;
  formError?: string;
  wangpResult?: WangpResult | null;
  reuseJob?: Partial<Job> | null;
  onReuseConsumed?: () => void;
  onAskOris?: (text: string) => void;
}

export default function CreateView({
  health,
  credStatus,
  models = [],
  presets = [],
  templates = [],
  onGoSetup,
  onSubmit,
  onValidate,
  submitting,
  validating,
  formError,
  wangpResult,
  reuseJob,
  onReuseConsumed,
  onAskOris,
}: CreateViewProps) {
  const [mode, setMode] = useState("text_to_video");
  const [prompt, setPrompt] = useState("");
  const [negativePrompt, setNegativePrompt] = useState("");
  const [modelType, setModelType] = useState("");
  const [resolution, setResolution] = useState("832x480");
  const [videoLength, setVideoLength] = useState(81);
  const [steps, setSteps] = useState(30);
  const [seed, setSeed] = useState(-1);
  const [settingsText, setSettingsText] = useState("");

  const [startImage, setStartImage] = useState<File | null>(null);
  const [endImage, setEndImage] = useState<File | null>(null);
  const [refVideo, setRefVideo] = useState<File | null>(null);
  const [templateName, setTemplateName] = useState("");
  const [promptMenuOpen, setPromptMenuOpen] = useState(false);
  const { message } = AntApp.useApp();
  const { prompts, save, remove, clear } = usePromptLibrary(message);

  // Upload caps come from the server (health.limits, i.e.
  // WANGP_MAX_UPLOAD_MB) so the client cannot drift from what the backend
  // will accept. Falling back to the documented default keeps the form usable
  // before the first health reply lands.
  const maxUploadMb = Number(health?.limits?.max_upload_mb) || 512;
  const mediaProblem = (file: File, kind: "image" | "video"): string => {
    const extOk =
      kind === "image"
        ? /\.(png|jpe?g|webp)$/i.test(file.name)
        : /\.(mp4|mov|webm|mkv|avi|gif)$/i.test(file.name);
    if (!extOk) {
      return kind === "image"
        ? `${file.name} is not an image this pipeline accepts (PNG, JPG or WEBP).`
        : `${file.name} is not a video this pipeline accepts (MP4, MOV, WEBM, MKV, AVI or GIF).`;
    }
    if (file.size > maxUploadMb * 1024 * 1024) {
      const sizeMb = Math.round((file.size / 1024 / 1024) * 10) / 10;
      return `${file.name} is ${sizeMb} MB — the studio accepts up to ${maxUploadMb} MB per file.`;
    }
    return "";
  };
  /** Reject a bad pick immediately instead of after a long upload. */
  const pickMedia =
    (setFile: (f: File | null) => void, kind: "image" | "video") => (file: File | null) => {
      if (!file) { setFile(null); return; }
      const problem = mediaProblem(file, kind);
      if (problem) { message.warning(problem); return; }
      setFile(file);
    };

  useEffect(() => {
    if (!reuseJob) return;
    if (reuseJob.mode) setMode(reuseJob.mode);
    if (typeof reuseJob.prompt === "string") setPrompt(reuseJob.prompt);
    if (typeof reuseJob.negative_prompt === "string") setNegativePrompt(reuseJob.negative_prompt);
    if (reuseJob.model_type) setModelType(reuseJob.model_type);
    if (reuseJob.resolution) setResolution(reuseJob.resolution);
    if (reuseJob.video_length) setVideoLength(Number(reuseJob.video_length));
    if (reuseJob.num_inference_steps) setSteps(Number(reuseJob.num_inference_steps));
    if (typeof reuseJob.seed === "number") setSeed(reuseJob.seed);
    // One-shot: tell App to drop it, so leaving and re-entering Create
    // later starts blank instead of resurrecting this prefill.
    onReuseConsumed?.();
  }, [reuseJob, onReuseConsumed]);

  const submitLabel =
    mode === "video_recreate"
      ? "Recreate video"
      : mode === "image_to_video"
        ? "Animate image"
        : "Create video";

  const allStarters = [...presets, ...templates];

  const applyTemplate = (name?: string) => {
    setTemplateName(name || "");
    const t = allStarters.find((x) => x.name === name);
    if (!t) return;
    if (t.mode) setMode(t.mode);
    if (t.model_type) setModelType(t.model_type);
    if (t.resolution) setResolution(t.resolution);
    if (t.video_length) setVideoLength(t.video_length);
    if (t.steps) setSteps(t.steps);
    const suffix = t.prompt_suffix;
    if (suffix && !prompt.includes(suffix)) {
      setPrompt((p) => (p.trim() ? `${p.trim()}, ${suffix}` : suffix));
    }
  };

  const buildFormData = () => {
    const fd = new FormData();
    fd.append("mode", mode);
    fd.append("prompt", prompt);
    if (negativePrompt) fd.append("negative_prompt", negativePrompt);
    if (modelType) fd.append("model_type", modelType);
    fd.append("resolution", resolution);
    fd.append("video_length", String(videoLength));
    fd.append("num_inference_steps", String(steps));
    fd.append("seed", String(seed));
    if (settingsText.trim()) fd.append("settings", settingsText);
    // Only the current mode's media slots are submitted: a file picked in
    // another mode stays in its (now hidden) slot but must not ride along.
    if (mode !== "video_recreate" && startImage) fd.append("start_image", startImage);
    if (mode === "image_to_video" && endImage) fd.append("end_image", endImage);
    if (mode === "video_recreate" && refVideo) fd.append("ref_video", refVideo);
    return fd;
  };

  // Validate the custom settings JSON here, not via a 422 round-trip.
  const settingsParseError = (() => {
    const raw = settingsText.trim();
    if (!raw) return "";
    try {
      const v: unknown = JSON.parse(raw);
      return v && typeof v === "object" && !Array.isArray(v)
        ? ""
        : "Custom settings must be a JSON object, e.g. {\"denoising_strength\": 0.8}";
    } catch {
      return "Custom settings is not valid JSON — check quotes and commas.";
    }
  })();

  // Re-entry guards: the mutation flags (submitting/validating) drive the
  // buttons, but a fast double-click or Ctrl+Enter must never queue twice.
  const handleFinish = () => {
    if (settingsParseError) { message.error(settingsParseError); return; }
    if (!submitting) onSubmit?.(buildFormData());
  };
  const handleValidate = () => {
    if (settingsParseError) { message.error(settingsParseError); return; }
    if (!validating && !submitting) onValidate?.(buildFormData());
  };

  const shapeLabel =
    resolution === "720x1280" ? "Vertical"
      : resolution === "1024x1024" ? "Square"
        : resolution === "1280x720" ? "HD"
          : "Landscape";
  const qualityLabel = steps <= 10 ? "Fast" : steps <= 22 ? "Balanced" : "Best";

  return (
    <div className="wv-create-wrap">
      {health?.mode === "colab" && credStatus && !credStatus.colab_url_set && (
        <div className="quickstart-box" role="region" aria-label="Connect GPU checklist">
          <div className="quickstart-title">Connect your GPU to start</div>
          <div className="quickstart-sub">Run the Colab notebook once, then paste the URL &amp; token in Setup.</div>
          <Space wrap size="small">
            <Button type="primary" size="small" onClick={onGoSetup}>Go to Setup</Button>
            <Button size="small" href={COLAB_URL} target="_blank" rel="noreferrer">Open Colab notebook</Button>
          </Space>
        </div>
      )}

      <div className="wv-prompt-card">
        <div className="wv-mode-row">
          <Segmented
            className="mode-segmented"
            size="large"
            value={mode}
            onChange={(v) => setMode(String(v))}
            options={MODE_OPTIONS}
          />
          {allStarters.length > 0 && (
            <Select
              allowClear
              aria-label="Antwan preset or template"
              placeholder="Antwan preset"
              value={templateName || undefined}
              onChange={(v?: string) => applyTemplate(v)}
              style={{ minWidth: 190 }}
              options={allStarters.map((t) => ({ value: t.name, label: t.name }))}
            />
          )}
        </div>

        <Text type="secondary" className="wv-mode-help">{MODE_HELP[mode]}</Text>

        <Form layout="vertical" onFinish={handleFinish}>
          <Form.Item style={{ marginBottom: 12 }}>
            <Input.TextArea
              className="wv-prompt-input"
              aria-label="Video prompt"
              rows={4}
              maxLength={8000}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => {
                if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                  e.currentTarget.form?.requestSubmit();
                }
              }}
              placeholder={
                mode === "image_to_video"
                  ? "Describe how the image should move…"
                  : mode === "video_recreate"
                    ? "Describe the new style or scene…"
                    : "Describe the video you want to create…"
              }
            />
          </Form.Item>

          <div className="wv-prompt-tools">
            <Popover
              open={promptMenuOpen}
              onOpenChange={setPromptMenuOpen}
              trigger="click"
              placement="bottomLeft"
              title={`Saved prompts (${prompts.length})`}
              content={
                <div className="wv-prompt-library">
                  {prompts.length === 0 ? (
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      Nothing saved yet — write a prompt and hit “Save prompt”.
                    </Text>
                  ) : (
                    <Space direction="vertical" size={4} style={{ width: "100%" }}>
                      {prompts.slice(0, 12).map((p) => (
                        <div key={p.id} className="wv-prompt-row">
                          <button
                            type="button"
                            className="wv-prompt-use"
                            title={p.text}
                            onClick={() => { setPrompt(p.text); setPromptMenuOpen(false); }}
                          >
                            {p.text.length > 72 ? `${p.text.slice(0, 72)}…` : p.text}
                          </button>
                          <Button
                            type="text"
                            size="small"
                            danger
                            icon={<DeleteOutlined />}
                            aria-label="Delete saved prompt"
                            onClick={() => remove(p.id)}
                          />
                        </div>
                      ))}
                      {prompts.length > 12 && (
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          +{prompts.length - 12} more
                        </Text>
                      )}
                      <Popconfirm title="Clear all saved prompts?" onConfirm={clear}>
                        <Button size="small" danger type="text" style={{ paddingLeft: 0 }}>
                          Clear all
                        </Button>
                      </Popconfirm>
                    </Space>
                  )}
                </div>
              }
            >
              <Button size="small" icon={<FolderOpenOutlined />}>
                Prompts{prompts.length ? ` (${prompts.length})` : ""}
              </Button>
            </Popover>
            <Button
              size="small"
              icon={<SaveOutlined />}
              disabled={!prompt.trim()}
              onClick={() => save(prompt)}
            >
              Save prompt
            </Button>
          </div>

          <div className="wv-media-row">
            {mode === "image_to_video" && (
              <>
                <MediaDropSlot file={startImage} onChange={pickMedia(setStartImage, "image")} label="Start image" accept="image/*" />
                <MediaDropSlot file={endImage} onChange={pickMedia(setEndImage, "image")} label="End image (optional)" accept="image/*" />
              </>
            )}
            {mode === "video_recreate" && (
              <MediaDropSlot file={refVideo} onChange={pickMedia(setRefVideo, "video")} label="Reference video" accept="video/*" />
            )}
            {mode === "text_to_video" && (
              <MediaDropSlot file={startImage} onChange={pickMedia(setStartImage, "image")} label="Reference image (optional)" accept="image/*" />
            )}
          </div>

          <Collapse
            ghost
            className="wv-advanced"
            items={[
              {
                key: "adv",
                label: `Advanced — ${shapeLabel} · ≈ ${((Number(videoLength) || 0) / 24).toFixed(0)}s · ${qualityLabel}`,
                children: (
                  <Space direction="vertical" size="middle" style={{ width: "100%" }}>
                    <Row gutter={12}>
                      <Col xs={24} md={8}>
                        <Text strong className="wv-label">Shape</Text>
                        <Segmented
                          block
                          aria-label="Shape"
                          value={["832x480", "1280x720", "720x1280", "1024x1024"].includes(resolution) ? resolution : undefined}
                          onChange={(v) => setResolution(String(v))}
                          options={[
                            { label: "Wide", value: "832x480" },
                            { label: "HD", value: "1280x720" },
                            { label: "Tall", value: "720x1280" },
                            { label: "Square", value: "1024x1024" },
                          ]}
                        />
                      </Col>
                      <Col xs={24} md={8}>
                        <Text strong className="wv-label">Length</Text>
                        <Segmented
                          block
                          aria-label="Length"
                          value={videoLength <= 81 ? 73 : videoLength <= 150 ? 121 : 193}
                          onChange={(v) => setVideoLength(Number(v))}
                          options={[
                            { label: "~3s", value: 73 },
                            { label: "~5s", value: 121 },
                            { label: "~8s", value: 193 },
                          ]}
                        />
                      </Col>
                      <Col xs={24} md={8}>
                        <Text strong className="wv-label">Quality</Text>
                        <Segmented
                          block
                          aria-label="Quality"
                          value={steps <= 10 ? 8 : steps <= 22 ? 20 : 30}
                          onChange={(v) => setSteps(Number(v))}
                          options={[
                            { label: "Fast", value: 8 },
                            { label: "Balanced", value: 20 },
                            { label: "Best", value: 30 },
                          ]}
                        />
                      </Col>
                    </Row>

                    <Row gutter={12}>
                      <Col xs={24} md={12}>
                        <Form.Item label="Negative prompt">
                          <Input value={negativePrompt} onChange={(e) => setNegativePrompt(e.target.value)} placeholder="blurry, deformed…" maxLength={8000} />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={12}>
                        <Form.Item label="Model (auto if blank)">
                          <AutoComplete
                            allowClear
                            value={modelType}
                            onChange={(v: string) => setModelType(v)}
                            placeholder="bernini / vace_14B / t2v_2_2 …"
                            options={models
                              .filter((m) => !m.mode || m.mode === mode)
                              .flatMap((m) => (m.model_type
                                ? [{ value: m.model_type, label: `${m.model_type} — ${m.name}` }]
                                : []))}
                          />
                        </Form.Item>
                      </Col>
                      <Col xs={12} md={8}>
                        <Form.Item label="Exact resolution">
                          <Select
                            value={resolution}
                            onChange={(v: string) => setResolution(v)}
                            options={["832x480", "1280x720", "720x1280", "1024x1024", "640x360"].map((v) => ({
                              value: v,
                              label: v,
                            }))}
                          />
                        </Form.Item>
                      </Col>
                      <Col xs={12} md={8}>
                        <Form.Item label="Seed (-1 = random)">
                          <Space.Compact style={{ width: "100%" }}>
                            <InputNumber value={seed} onChange={(v) => setSeed(Number(v ?? -1))} style={{ width: "100%" }} />
                            <Button
                              icon={<ReloadOutlined />}
                              aria-label="Random seed"
                              onClick={() => setSeed(Math.floor(Math.random() * 1000000000))}
                            />
                          </Space.Compact>
                        </Form.Item>
                      </Col>
                    </Row>

                    <Form.Item
                      label="Custom settings JSON (optional)"
                      style={{ marginBottom: 0 }}
                      validateStatus={settingsParseError ? "error" : undefined}
                      help={settingsParseError || undefined}
                    >
                      <Input.TextArea
                        rows={3}
                        value={settingsText}
                        onChange={(e) => setSettingsText(e.target.value)}
                        placeholder='{"denoising_strength": 0.8}'
                      />
                    </Form.Item>
                  </Space>
                ),
              },
            ]}
          />

          {formError && <Alert type="error" showIcon message={formError} style={{ marginBottom: 12 }} />}

          <div className="wv-submit-bar">
            <Button
              type="primary"
              htmlType="submit"
              size="large"
              className="wv-primary-btn"
              loading={submitting}
              disabled={submitting}
              icon={<SendOutlined />}
            >
              {submitLabel}
            </Button>
            <Button size="large" icon={<ExperimentOutlined />} loading={validating} disabled={validating || submitting} onClick={handleValidate}>
              Validate
            </Button>
            {onAskOris && (
              <Button
                size="large"
                disabled={!prompt.trim()}
                onClick={() => onAskOris(`Refine this ${mode} video prompt to be more cinematic and specific: "${prompt.trim()}"`)}
              >
                Refine with Oris
              </Button>
            )}
          </div>
        </Form>

        {wangpResult && (
          <Alert
            style={{ marginTop: 14 }}
            type={wangpResult.ok ? "success" : "warning"}
            showIcon
            message={wangpResult.ok ? "Validated by WanGP pipeline" : "WanGP check returned warnings"}
            description={
              <pre style={{ margin: 0, maxHeight: 160, overflow: "auto", fontSize: 12 }}>
                {JSON.stringify(wangpResult, null, 2)}
              </pre>
            }
          />
        )}
      </div>
    </div>
  );
}
