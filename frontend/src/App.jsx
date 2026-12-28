import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert, App as AntApp, AutoComplete, Button, Card, Checkbox, Col, Collapse,
  Descriptions, Drawer, Modal, Empty, Form, Input, InputNumber, Layout, Popconfirm, Progress,
  Row, Segmented, Select, Space, Steps, Tag, Tabs, Typography, Upload,
} from "antd";
import {
  CloudUploadOutlined, CopyOutlined, DeleteOutlined, DownloadOutlined, FolderOpenOutlined, PaperClipOutlined, PictureOutlined,
  AppstoreOutlined, ExperimentOutlined, PlayCircleOutlined, PlusOutlined, ReloadOutlined, RobotOutlined, SendOutlined,
  SearchOutlined, SettingOutlined, SyncOutlined, UnorderedListOutlined, UserOutlined, VideoCameraOutlined, EyeOutlined, QuestionCircleOutlined,
} from "@ant-design/icons";
import { Bubble, Conversations, Prompts, Sender, ThoughtChain, Welcome } from "@ant-design/x";

const { Header, Content, Footer } = Layout;
const { Text, Paragraph } = Typography;

const MODE_OPTIONS = [
  { value: "text_to_video", label: "Text→Video", icon: <VideoCameraOutlined /> },
  { value: "image_to_video", label: "Image→Video", icon: <PictureOutlined /> },
  { value: "video_recreate", label: "Recreate", icon: <ReloadOutlined /> },
];
const MODE_HELP = {
  text_to_video: "Type a prompt — the model imagines the video from your words.",
  image_to_video: "Upload a start image, then describe how it should move.",
  video_recreate: "Upload a video to copy its motion and camera, then describe the change.",
};
const STATUS_COLORS = {
  queued: "default", running: "processing", succeeded: "success",
  failed: "error", cancelled: "warning",
};
const CREATE_DRAFT_KEY = "antwan.createDraft.v1";

async function apiJson(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

export default function App() {
  const { message } = AntApp.useApp();
  const [health, setHealth] = useState(null);
  const [wangpInfo, setWangpInfo] = useState(null);
  const [models, setModels] = useState([]);
  const [templates, setTemplates] = useState([]);
  const [templateName, setTemplateName] = useState("");
  const [jobs, setJobs] = useState([]);
  const [wangpValidating, setWangpValidating] = useState(false);
  const [wangpResult, setWangpResult] = useState(null);

  // Credentials panel: Colab bridge + Oris LLM creds, saved server-side only
  const [credStatus, setCredStatus] = useState(null);
  const [credMode, setCredMode] = useState("colab");
  const [credColabUrl, setCredColabUrl] = useState("");
  const [credColabToken, setCredColabToken] = useState("");
  const [credLlmKey, setCredLlmKey] = useState("");
  const [credLlmBase, setCredLlmBase] = useState("https://api.openai.com/v1");
  const [credLlmModel, setCredLlmModel] = useState("");
  const [credLlmFallback, setCredLlmFallback] = useState("");
  const [clearColabToken, setClearColabToken] = useState(false);
  const [clearLlmKey, setClearLlmKey] = useState(false);
  const [credSaving, setCredSaving] = useState(false);
  const [credTesting, setCredTesting] = useState(false);
  const [testJobBusy, setTestJobBusy] = useState(false);
  const [credTest, setCredTest] = useState(null);

  // Current tab: AntD Tabs bar (desktop) + bottom tab bar (mobile) switch pages.
  // Page state lives here (not in the panels), so switching keeps form/chat state.
  const [page, setPage] = useState("create");
  const [apiKey, setApiKey] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [jobFilter, setJobFilter] = useState("all");
  const [jobSort, setJobSort] = useState("new"); // new = newest first (API order), old = reversed
  const [jobModeFilter, setJobModeFilter] = useState("all");
  const [jobSearch, setJobSearch] = useState("");
  const [galleryType, setGalleryType] = useState("all"); // all | video | image
  const [lightbox, setLightbox] = useState(null); // {job, name} open in the viewer
  const [usingGalleryItem, setUsingGalleryItem] = useState(false);
  const [jobDetail, setJobDetail] = useState(null); // job snapshot shown in the details drawer
  const [gallerySelected, setGallerySelected] = useState(() => new Set()); // "jobId/name" keys picked for ZIP
  const [galleryZipBusy, setGalleryZipBusy] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteQuery, setPaletteQuery] = useState("");
  const [paletteIndex, setPaletteIndex] = useState(0);
  const [formError, setFormError] = useState("");

  // create-job form state (also used as Agent "template" defaults)
  const [mode, setMode] = useState("video_recreate");
  const [prompt, setPrompt] = useState("");
  const [negativePrompt, setNegativePrompt] = useState("");
  const [modelType, setModelType] = useState("");
  const [resolution, setResolution] = useState("832x480");
  const [videoLength, setVideoLength] = useState(81);
  const [steps, setSteps] = useState(30);
  const [seed, setSeed] = useState(-1);
  const [settingsText, setSettingsText] = useState("");
  // Prompting media slots (assembled into files[] in mode order when submitting)
  const [startImage, setStartImage] = useState(null); // File | null (i2v start frame / t2v reference)
  const [endImage, setEndImage] = useState(null);     // File | null (i2v end frame)
  const [refVideo, setRefVideo] = useState(null);     // File | null (recreate guide video)
  const [refImages, setRefImages] = useState([]);     // File[] (recreate reference images)
  const [draftReady, setDraftReady] = useState(false); // true once any saved draft is restored

  // Create draft autosave: text/settings fields only (browser File objects cannot be restored).
  useEffect(() => {
    try {
      const raw = localStorage.getItem(CREATE_DRAFT_KEY);
      if (raw) {
        const d = JSON.parse(raw);
        if (d && typeof d === "object") {
          if (MODE_OPTIONS.some((o) => o.value === d.mode)) setMode(d.mode);
          if (typeof d.prompt === "string") setPrompt(d.prompt);
          if (typeof d.negativePrompt === "string") setNegativePrompt(d.negativePrompt);
          if (typeof d.modelType === "string") setModelType(d.modelType);
          if (typeof d.resolution === "string" && d.resolution) setResolution(d.resolution);
          if (typeof d.settingsText === "string") setSettingsText(d.settingsText);
          if (typeof d.templateName === "string") setTemplateName(d.templateName);
          if (Number.isFinite(d.videoLength)) setVideoLength(d.videoLength);
          if (Number.isFinite(d.steps)) setSteps(d.steps);
          if (Number.isFinite(d.seed)) setSeed(d.seed);
        }
      }
    } catch { /* corrupted draft ignored */ }
    setDraftReady(true);
  }, []);

  useEffect(() => {
    if (!draftReady) return undefined;
    const t = setTimeout(() => {
      try {
        localStorage.setItem(CREATE_DRAFT_KEY, JSON.stringify({
          mode, prompt, negativePrompt, modelType, resolution,
          videoLength, steps, seed, settingsText, templateName,
        }));
      } catch { /* storage full/blocked: draft is best-effort */ }
    }, 300);
    return () => clearTimeout(t);
  }, [draftReady, mode, prompt, negativePrompt, modelType, resolution, videoLength, steps, seed, settingsText, templateName]);

  function clearCreateDraft() {
    try { localStorage.removeItem(CREATE_DRAFT_KEY); } catch { /* ignore */ }
    setMode("video_recreate"); setPrompt(""); setNegativePrompt("");
    setModelType(""); setTemplateName(""); setResolution("832x480");
    setVideoLength(81); setSteps(30); setSeed(-1); setSettingsText("");
    setFormError("");
  }

  // Agent state
  const [sessions, setSessions] = useState([]);
  const [sessionId, setSessionId] = useState(null);
  const [agentMessages, setAgentMessages] = useState([]);
  const [agentInput, setAgentInput] = useState("");
  const [agentFiles, setAgentFiles] = useState([]);
  const [attachingLatest, setAttachingLatest] = useState(false);
  const [agentSending, setAgentSending] = useState(false);
  const [agentProfile, setAgentProfile] = useState("general"); // Oris agent bundle (general/media/creator)
  const [liveTurn, setLiveTurn] = useState(null); // streamed reply in flight: {thoughts, steps, reply}
  const streamAbortRef = useRef(null); // Stop button aborts the in-flight stream
  const [dragOver, setDragOver] = useState(false); // media drag overlay on Create
  const [agentError, setAgentError] = useState("");

  // Simple UI: Single video vs Series (multi-shot) — Agent panel switch
  const [agentMode, setAgentMode] = useState("single"); // "single" | "series"
  const [seriesTopic, setSeriesTopic] = useState("");
  const [seriesShots, setSeriesShots] = useState(4);
  const [seriesStyle, setSeriesStyle] = useState("");
  const [seriesFiles, setSeriesFiles] = useState([]);
  const [seriesBusy, setSeriesBusy] = useState(false);
  const [seriesError, setSeriesError] = useState("");
  const chatEndRef = useRef(null);

  const authHeaders = useCallback(() => {
    const h = {};
    if (apiKey.trim()) h["X-API-Key"] = apiKey.trim();
    return h;
  }, [apiKey]);

  const loadHealth = useCallback(async () => {
    try { setHealth(await apiJson("/api/health")); } catch { setHealth(null); }
  }, []);

  const loadModels = useCallback(async () => {
    try { setModels((await apiJson("/api/models")).models || []); } catch { setModels([]); }
  }, []);

  const loadTemplates = useCallback(async () => {
    try { setTemplates((await apiJson("/api/oris/templates")).templates || []); } catch { setTemplates([]); }
  }, []);

  const loadWangp = useCallback(async () => {
    try { setWangpInfo(await apiJson("/api/wangp")); } catch { setWangpInfo(null); }
  }, []);

  const loadCredentials = useCallback(async () => {
    try {
      const s = await apiJson("/api/credentials");
      setCredStatus(s);
      setCredMode(s.mode === "live" ? "colab" : s.mode || "colab");
      setCredColabUrl(s.colab_url || "");
      setCredLlmBase(s.llm_base_url || "https://api.openai.com/v1");
      setCredLlmModel(s.llm_model || "");
      setCredLlmFallback(s.llm_fallback_model || "");
    } catch { setCredStatus(null); }
  }, []);

  const loadJobs = useCallback(async () => {
    try { setJobs((await apiJson("/api/jobs?limit=500")).jobs || []); } catch { /* keep old list */ }
  }, []);

  useEffect(() => {
    loadHealth(); loadModels(); loadJobs(); loadWangp(); loadCredentials(); loadTemplates();
    const t = setInterval(() => { if (!document.hidden) loadJobs(); }, 2000); // don't poll a background tab
    return () => clearInterval(t);
  }, [loadHealth, loadModels, loadJobs, loadWangp, loadCredentials, loadTemplates]);

  function applyTemplate(name) {
    setTemplateName(name || "");
    const t = templates.find((x) => x.name === name);
    if (!t) return;
    setMode(t.mode);
    setModelType(t.model_type || "");
    const d = t.defaults || {};
    if (d.resolution) setResolution(d.resolution);
    if (d.video_length) setVideoLength(d.video_length);
    if (d.num_inference_steps) setSteps(d.num_inference_steps);
    if (d.seed !== undefined) setSeed(d.seed);
    message.success(`Template applied: ${t.name} (${t.model_type}) — adjust anything below.`);
  }

  // ---------------- create job / validate (shared form handling) ----------------
  // Friendly pre-submit check: required media must be attached first,
  // so the user hears it instantly instead of getting a failed job.
  function missingMediaHint() {
    if (mode === "image_to_video" && !startImage)
      return "Add a start image first — that's the first frame WanGP will animate from.";
    if (mode === "video_recreate" && !refVideo)
      return "Add a reference video first — its motion and camera guide the result.";
    return null;
  }

  const settingsJsonState = (() => {
    const t = settingsText.trim();
    if (!t) return null;
    try {
      const v = JSON.parse(t);
      if (!(v && typeof v === "object" && !Array.isArray(v)))
        return { ok: false, msg: 'Settings must be a JSON object, e.g. {"denoising_strength":0.8}' };
      const formKeys = ["mode", "prompt", "negative_prompt", "model_type", "resolution", "video_length", "num_inference_steps", "seed"];
      return { ok: true, applyable: formKeys.some((k) => k in v) };
    } catch (e) { return { ok: false, msg: `Invalid JSON: ${e.message}` }; }
  })();

  const submitLabel = mode === "video_recreate" ? "Recreate video"
    : mode === "image_to_video" ? "Animate image"
    : "Create video";

  // Both actions submit the same form fields; parse + pack them in one place.
  function parseFormSettings() {
    if (!settingsText.trim()) return {};
    try { return JSON.parse(settingsText); }
    catch { setFormError("Advanced settings is not valid JSON."); return null; }
  }

  function buildJobFormData(extra) {
    const fd = new FormData();
    fd.set("mode", mode); fd.set("prompt", prompt); fd.set("negative_prompt", negativePrompt);
    fd.set("model_type", modelType); fd.set("resolution", resolution);
    fd.set("video_length", String(videoLength)); fd.set("num_inference_steps", String(steps));
    fd.set("seed", String(seed)); fd.set("settings", JSON.stringify(extra));
    // Media slots -> files[] in the order build_settings() expects per mode:
    // i2v: [start, end, refs...] · recreate: [guide video, refs...] · else: any refs.
    const ordered = [];
    if (mode === "image_to_video") {
      if (startImage) ordered.push(startImage);
      if (endImage) ordered.push(endImage);
      ordered.push(...refImages);
    } else if (mode === "video_recreate") {
      if (refVideo) ordered.push(refVideo);
      ordered.push(...refImages);
      if (startImage) ordered.push(startImage);
    } else {
      if (startImage) ordered.push(startImage);
      if (refVideo) ordered.push(refVideo);
      ordered.push(...refImages);
    }
    ordered.forEach((f) => fd.append("files", f));
    return fd;
  }

  // Single-file media slot (start/end image, reference video)
  const mediaSlot = (file, setFile, pickLabel, accept) => (
    <Upload className="upload-slot" accept={accept} maxCount={1}
      beforeUpload={(f) => { setFile(f); return false; }}
      onRemove={() => setFile(null)}
      fileList={file ? [{ uid: "1", name: file.name, status: "done" }] : []}>
      <Button icon={<CloudUploadOutlined />}>{pickLabel}</Button>
    </Upload>
  );

  // Multi-file media slot (reference images)
  const multiSlot = (list, setList, pickLabel, accept) => (
    <Upload className="upload-slot" multiple accept={accept}
      beforeUpload={(f) => { setList((prev) => [...prev, f]); return false; }}
      onRemove={(file) => setList((prev) => prev.filter((_, i) => String(i) !== file.uid))}
      fileList={list.map((f, i) => ({ uid: String(i), name: f.name, status: "done" }))}>
      <Button icon={<CloudUploadOutlined />}>{pickLabel}</Button>
    </Upload>
  );

  async function submitJob() {
    setFormError("");
    const extra = parseFormSettings();
    if (extra === null) return;
    const hint = missingMediaHint();
    if (hint) { setFormError(hint); message.warning(hint); return; }
    setSubmitting(true);
    try {
      await apiJson("/api/jobs", { method: "POST", body: buildJobFormData(extra), headers: authHeaders() });
      message.success("Job created — watch its progress below.");
      setPrompt(""); setStartImage(null); setEndImage(null); setRefVideo(null); setRefImages([]);
      loadJobs();
    } catch (e) { setFormError(e.message); }
    finally { setSubmitting(false); }
  }

  async function validateWithWangp() {
    setFormError("");
    const extra = parseFormSettings();
    if (extra === null) return;
    const hint = missingMediaHint();
    if (hint) { setFormError(hint); message.warning(hint); return; }
    setWangpValidating(true);
    setWangpResult(null);
    try {
      const res = await apiJson("/api/wangp/validate", { method: "POST", body: buildJobFormData(extra), headers: authHeaders() });
      setWangpResult(res);
      if (res.valid) message.success("Real WanGP accepted these settings ([OK] dry-run).");
      else message.warning("WanGP dry-run did not pass — see the details below.");
    } catch (e) {
      setWangpResult({ ok: false, valid: false, output: [e.message, e.detail].filter(Boolean).join("\n") });
    } finally { setWangpValidating(false); }
  }

  async function saveCredentials() {
    setCredSaving(true);
    try {
      const s = await apiJson("/api/credentials", {
        method: "POST",
        headers: { ...authHeaders(), "Content-Type": "application/json" },
        body: JSON.stringify({
          mode: credMode, colab_url: credColabUrl, colab_token: credColabToken,
          llm_api_key: credLlmKey, llm_base_url: credLlmBase, llm_model: credLlmModel,
          llm_fallback_model: credLlmFallback,
          clear_colab_token: clearColabToken, clear_llm_key: clearLlmKey,
        }),
      });
      setCredStatus(s);
      setCredColabToken(""); setCredLlmKey("");
      setClearColabToken(false); setClearLlmKey(false);
      message.success("Credentials saved on this server and applied — no restart needed.");
      loadHealth(); loadWangp(); loadCredentials();
    } catch (e) { message.error(e.message); }
    finally { setCredSaving(false); }
  }

  async function testColab() {
    setCredTesting(true);
    setCredTest(null);
    try {
      const res = await apiJson("/api/credentials/test-colab", { method: "POST", headers: authHeaders() });
      setCredTest(res);
      if (res.ok && res.wan_found) {
        setCredMode("colab");
        message.success("Colab bridge ready — mode set to colab, now click Save credentials.");
      }
    } catch (e) { setCredTest({ ok: false, error: e.message }); }
    finally { setCredTesting(false); }
  }

  async function copyColabUrl() {
    const url = credStatus?.colab_url || credColabUrl;
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      message.success("Colab URL copied — paste it anywhere you need it.");
    } catch {
      message.warning("Browser blocked one-tap copy — long-press the URL field to copy it manually.");
    }
  }

  async function sendTestJob() {
    setTestJobBusy(true);
    try {
      const fd = new FormData();
      fd.set("mode", "text_to_video");
      fd.set("prompt", "Connection test from Antwan: a small red circle drifting across a plain background");
      fd.set("negative_prompt", "");
      fd.set("model_type", modelType || "ltx2_25_22B_distilled");
      fd.set("resolution", "640x360");
      fd.set("video_length", "17");
      fd.set("num_inference_steps", "8");
      fd.set("seed", "-1");
      fd.set("settings", "{}");
      const job = await apiJson("/api/jobs", { method: "POST", body: fd, headers: authHeaders() });
      message.success(`Test job ${String(job.id).slice(0, 8)}… sent via the Colab pipeline — watch it in Jobs.`);
      loadJobs();
      setPage("jobs");
    } catch (e) { message.error(e.message); }
    finally { setTestJobBusy(false); }
  }

  async function jobAction(job, action) {
    try {
      if (action === "delete") {
        const res = await fetch(`/api/jobs/${job.id}`, { method: "DELETE", headers: authHeaders() });
        if (!res.ok && res.status !== 204) throw new Error(`Delete failed (${res.status})`);
      } else {
        await apiJson(`/api/jobs/${job.id}/${action}`, { method: "POST", headers: authHeaders() });
      }
      if (action === "delete") setJobDetail((cur) => (cur?.id === job.id ? null : cur));
      loadJobs();
    } catch (e) { message.error(e.message); }
  }

  // Load a past job's settings back into the Create form (regenerate / remix).
  // Files can't be re-attached by the browser — re-attach media if the mode needs it.
  function applySettingsJson() {
    let v;
    try { v = JSON.parse(settingsText); } catch { message.error("Invalid JSON — cannot apply"); return; }
    if (v && MODE_OPTIONS.some((o) => o.value === v.mode)) setMode(v.mode);
    if (v?.prompt != null) setPrompt(String(v.prompt));
    if (v?.negative_prompt != null) setNegativePrompt(String(v.negative_prompt));
    if (v?.model_type) setModelType(String(v.model_type));
    if (v?.resolution) setResolution(String(v.resolution));
    if (v?.video_length != null) setVideoLength(Number(v.video_length));
    if (v?.num_inference_steps != null) setSteps(Number(v.num_inference_steps));
    if (v?.seed != null) setSeed(Number(v.seed));
    message.success("Settings JSON applied to the form");
  }

  async function attachLatestOutputToChat() {
    const job = jobs.find((j) => (j.output_names || []).length);
    if (!job) { message.info("No finished outputs yet — generate a video first"); return; }
    const name = job.output_names[0];
    setAttachingLatest(true);
    try {
      const res = await fetch(`/api/jobs/${job.id}/files/${encodeURIComponent(name)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const file = new File([blob], name, { type: blob.type || "application/octet-stream" });
      setAgentFiles((prev) => [...prev, file]);
      message.success(`Attached ${name} from your latest job`);
    } catch {
      message.error("Could not attach the latest output — try the attach button in the composer");
    } finally {
      setAttachingLatest(false);
    }
  }

  function exportTranscript() {
    const lines = ["# Oris chat transcript", ""];
    for (const m of agentMessages) {
      lines.push(`## ${m.role === "user" ? "You" : "Oris"}`, "", m.content || "", "");
      for (const st of m.steps || []) {
        lines.push(`- tool **${st.tool}** → ${st.status}${st.job_id ? ` (job ${st.job_id.slice(0, 8)}…)` : ""}: ${st.summary || ""}`);
      }
      if (m.steps?.length) lines.push("");
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = "oris-chat.md"; a.click();
    URL.revokeObjectURL(url);
  }

  function jobSettingsPayload(job) {
    return {
      mode: job.mode, prompt: job.prompt, negative_prompt: job.negative_prompt || "",
      model_type: job.model_type, resolution: job.resolution,
      video_length: job.video_length, num_inference_steps: job.num_inference_steps,
      seed: job.seed, settings: job.settings || {},
    };
  }

  async function copyJobSettings(job) {
    try {
      await navigator.clipboard.writeText(JSON.stringify(jobSettingsPayload(job), null, 2));
      message.success("Job settings copied as JSON");
    } catch {
      message.error("Clipboard unavailable — check browser permissions");
    }
  }

  function downloadJobSettings(job) {
    const blob = new Blob([JSON.stringify(jobSettingsPayload(job), null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `antwan-job-${String(job.id).slice(0, 8)}-settings.json`; a.click();
    URL.revokeObjectURL(url);
    message.success("Settings JSON downloaded");
  }

  async function copyJobId(jobId) {
    try {
      await navigator.clipboard.writeText(jobId);
      message.success("Job ID copied");
    } catch {
      message.error("Clipboard unavailable — check browser permissions");
    }
  }

  function openInGallery(job, name) {
    if (!name) return;
    setGalleryType("all");
    setLightbox({ job, name });
    setPage("gallery");
  }

  function reuseJob(job) {
    setMode(job.mode); setPrompt(job.prompt || ""); setNegativePrompt(job.negative_prompt || "");
    setModelType(job.model_type || ""); setTemplateName("");
    if (job.resolution) setResolution(job.resolution);
    if (job.video_length) setVideoLength(job.video_length);
    if (job.num_inference_steps) setSteps(job.num_inference_steps);
    if (job.seed !== undefined && job.seed !== null) setSeed(job.seed);
    setSettingsText(job.settings && Object.keys(job.settings).length ? JSON.stringify(job.settings, null, 2) : "");
    setFormError(""); setWangpResult(null);
    setPage("create"); // page effect scrolls to top; the form state is already loaded
    message.success("Settings loaded into Create — attach media again if this mode needs it.");
  }

  async function useGalleryItemInCreate(job, name) {
    const url = `/api/jobs/${job.id}/files/${encodeURIComponent(name)}`;
    const isVideo = /\.(mp4|webm|mov)$/i.test(name);
    setUsingGalleryItem(true);
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const file = new File([blob], name, { type: blob.type || (isVideo ? "video/mp4" : "image/png") });
      if (isVideo) {
        setRefVideo(file);
        setMode("video_recreate");
        message.success("Guide video attached in Create — add a prompt and generate");
      } else if (mode === "video_recreate") {
        setRefImages((prev) => [...prev, file]);
        message.success("Reference image attached in Create");
      } else {
        setStartImage(file);
        message.success(mode === "image_to_video" ? "Start image attached in Create" : "Reference image attached in Create");
      }
      setFormError(""); setLightbox(null); setPage("create");
    } catch {
      message.error("Could not load that output into Create — try Download instead");
    } finally {
      setUsingGalleryItem(false);
    }
  }

  // ---------------- Agent ----------------
  const loadSessions = useCallback(async (selectFirst = false) => {
    try {
      const { sessions: list } = await apiJson("/api/oris/sessions");
      setSessions(list || []);
      if (selectFirst || !sessionId) {
        const first = (list || [])[0];
        if (first) setSessionId(first.id);
      }
    } catch { /* ignore */ }
  }, [sessionId]);

  const loadMessages = useCallback(async (sid) => {
    if (!sid) { setAgentMessages([]); return; }
    try { setAgentMessages((await apiJson(`/api/oris/sessions/${sid}`)).messages || []); }
    catch { setAgentMessages([]); }
  }, []);

  useEffect(() => { loadSessions(true); }, []); // once on mount
  useEffect(() => { loadMessages(sessionId); }, [sessionId, loadMessages]);
  useEffect(() => { chatEndRef.current?.scrollIntoView({ behavior: "smooth" }); }, [agentMessages]);

  // Paste or drop media straight into the right Create slot (image -> start/reference, video -> reference guide)
  function placeMediaFiles(files, verb) {
    const imgs = files.filter((f) => f.type.startsWith("image/"));
    const vids = files.filter((f) => f.type.startsWith("video/"));
    const placed = [];
    if (imgs.length && mode === "video_recreate") { setRefImages((p) => [...p, ...imgs]); placed.push(`${imgs.length} reference image(s)`); }
    else if (imgs.length) { setStartImage(imgs[0]); placed.push("start image"); }
    if (vids.length && mode === "video_recreate") { setRefVideo(vids[0]); placed.push("reference video"); }
    if (placed.length) message.success(`${verb} into Create: ${placed.join(" + ")}`);
    return placed.length > 0;
  }

  useEffect(() => {
    const onPaste = (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (!files.length) return;
      if (page === "create" && placeMediaFiles(files, "Pasted")) e.preventDefault();
      else if (page === "agent") {
        setAgentFiles((p) => [...p, ...files]);
        e.preventDefault();
        message.success(`Pasted ${files.length} attachment(s) to chat`);
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [page, mode]);

  useEffect(() => {
    if (page !== "create" && page !== "agent") return undefined;
    let counter = 0;
    const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
    const onDragEnter = (e) => { if (hasFiles(e)) { counter++; setDragOver(true); } };
    const onDragLeave = () => { counter--; if (counter <= 0) { counter = 0; setDragOver(false); } };
    const onDragOver = (e) => { if (hasFiles(e)) e.preventDefault(); };
    const onDrop = (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      counter = 0; setDragOver(false);
      const fs = [...(e.dataTransfer.files || [])];
      if (page === "create") placeMediaFiles(fs, "Dropped");
      else if (fs.length) {
        setAgentFiles((p) => [...p, ...fs]);
        message.success(`Dropped ${fs.length} attachment(s) to chat`);
      }
    };
    window.addEventListener("dragenter", onDragEnter);
    window.addEventListener("dragleave", onDragLeave);
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragenter", onDragEnter);
      window.removeEventListener("dragleave", onDragLeave);
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("drop", onDrop);
      setDragOver(false);
    };
  }, [page, mode]);

  async function newSession() {
    try {
      const s = await apiJson("/api/oris/sessions", {
        method: "POST", headers: { ...authHeaders(), "Content-Type": "application/json" }, body: "{}",
      });
      setSessionId(s.id);
      setSessions((prev) => [{...s, message_count: 0}, ...prev]);
    } catch (e) { setAgentError(e.message); }
  }

  async function deleteSession() {
    if (!sessionId) return;
    try {
      await fetch(`/api/oris/sessions/${sessionId}`, { method: "DELETE", headers: authHeaders() });
      setSessionId(null); setAgentMessages([]);
      await loadSessions(true);
    } catch (e) { setAgentError(e.message); }
  }

  async function sendToAgent(text) {
    const value = (text ?? agentInput).trim();
    if (!value && agentFiles.length === 0) return;
    setAgentError(""); setAgentSending(true);
    setLiveTurn({ thoughts: [], steps: [], reply: "" });
    try {
      let sid = sessionId;
      if (!sid) {
        const s = await apiJson("/api/oris/sessions", {
          method: "POST", headers: { ...authHeaders(), "Content-Type": "application/json" }, body: "{}",
        });
        sid = s.id; setSessionId(sid);
      }
      const fd = new FormData();
      fd.set("message", value);
      fd.set("context", JSON.stringify({
        model_type: modelType || undefined, resolution,
        // only send non-defaults so model templates keep their own steps/length/seed
        ...(videoLength !== 81 ? { video_length: videoLength } : {}),
        ...(steps !== 30 ? { num_inference_steps: steps } : {}),
        ...(seed !== -1 ? { seed } : {}),
        ...(agentProfile !== "general" ? { agent_profile: agentProfile } : {}),
      }));
      agentFiles.forEach((f) => fd.append("files", f));
      // Streamed reply: thoughts + tool steps appear live (SSE data frames);
      // if streaming is unavailable, fall back to the one-shot endpoint.
      let streamRes = null;
      const aborter = new AbortController();
      streamAbortRef.current = aborter;
      try { streamRes = await fetch(`/api/oris/sessions/${sid}/messages/stream`, { method: "POST", body: fd, headers: authHeaders(), signal: aborter.signal }); }
      catch (e) { if (e.name === "AbortError") throw e; streamRes = null; }
      if (!streamRes || !streamRes.ok || !streamRes.body) {
        await apiJson(`/api/oris/sessions/${sid}/messages`, { method: "POST", body: fd, headers: authHeaders() });
      } else {
        const reader = streamRes.body.getReader();
        try {
        const dec = new TextDecoder();
        let buf = "";
        for (;;) {
          const { done, value: chunk } = await reader.read();
          if (done) break;
          buf += dec.decode(chunk, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const frame = buf.slice(0, idx); buf = buf.slice(idx + 2);
            const line = frame.split("\n").find((l) => l.startsWith("data:"));
            if (!line) continue;
            const ev = JSON.parse(line.slice(5).trim());
            if (ev.type === "thought") setLiveTurn((t) => t && { ...t, thoughts: [...t.thoughts, ev.text] });
            else if (ev.type === "tool") setLiveTurn((t) => t && { ...t, steps: [...t.steps, ev.step] });
            else if (ev.type === "final") setLiveTurn((t) => t && { ...t, reply: ev.text });
            else if (ev.type === "error") throw new Error(ev.message || "Oris failed");
          }
        }
        } catch (e) { if (e.name !== "AbortError") throw e; } // user pressed Stop: reload partial turn below
      }
      setAgentInput(""); setAgentFiles([]);
      await loadMessages(sid); await loadSessions(); loadJobs();
    } catch (e) { if (e.name !== "AbortError") setAgentError(e.message); }
    finally { setAgentSending(false); setLiveTurn(null); }
  }

  async function generateSeries() {
    setSeriesError("");
    if (!seriesTopic.trim()) { setSeriesError("Describe your series first (e.g. “a robot learning to surf”)."); return; }
    setSeriesBusy(true);
    try {
      let sid = sessionId;
      if (!sid) {
        const s = await apiJson("/api/oris/sessions", {
          method: "POST", headers: { ...authHeaders(), "Content-Type": "application/json" }, body: "{}",
        });
        sid = s.id; setSessionId(sid);
      }
      const fd = new FormData();
      fd.set("topic", seriesTopic.trim());
      fd.set("shot_count", String(seriesShots));
      fd.set("mode", mode); // reuse the main form's mode/model as the series template
      fd.set("model_type", modelType);
      fd.set("style_prompt", seriesStyle);
      fd.set("resolution", resolution);
      fd.set("video_length", String(videoLength));
      fd.set("num_inference_steps", String(steps));
      fd.set("seed", String(seed));
      seriesFiles.forEach((f) => fd.append("files", f));
      const result = await apiJson(`/api/oris/sessions/${sid}/series`, { method: "POST", body: fd, headers: authHeaders() });
      message.success(`Series queued: ${result.shots.length} shots (see Jobs)`);
      setSeriesFiles([]);
      await loadMessages(sid); await loadSessions(); loadJobs();
    } catch (e) { setSeriesError(e.message); }
    finally { setSeriesBusy(false); }
  }

  const agent = health?.oris || health?.antwan || health?.agent || {};  // Oris, the model inside Antwan (former-name aliases kept)

  const thoughtItems = (steps) => (steps || []).map((s, i) => ({
    key: String(i),
    title: `${s.tool} — ${s.status}`,
    description: s.job_id ? `job ${s.job_id.slice(0, 8)}…` : undefined,
    content: (
      <>{s.thought && <div className="step-thought">💭 {s.thought}</div>}<pre className="tool-detail">
        {s.shots?.length && s.shots[0].job_id
          ? s.shots.map((sh) => `Shot ${sh.shot}: ${sh.prompt}  [job ${String(sh.job_id).slice(0, 8)}…]`).join("\n")
          : s.shots ? JSON.stringify(s.shots, null, 1)
          : s.tool === "list_templates" ? (s.summary || "")
          : s.preflight ? JSON.stringify(s.preflight, null, 1)
          : s.live && Object.keys(s.live).length ? JSON.stringify(s.live, null, 1)
          : s.settings ? JSON.stringify(s.settings, null, 1)
          : s.summary || ""}
      </pre></>
    ),
  }));

  const bubbleItems = agentMessages.map((m) => ({
    key: m.id,
    role: m.role,
    content: (
      <div>
        <div style={{ whiteSpace: "pre-wrap" }}>{m.content}</div>
        {m.attachments?.length > 0 && <div><Text type="secondary">{m.attachments.join(", ")}</Text></div>}
        {m.role === "assistant" && m.steps?.length > 0 && (
          <ThoughtChain
            style={{ marginTop: 8 }}
            items={thoughtItems(m.steps)}
          />
        )}
      </div>
    ),
  }));

  if (liveTurn) {
    bubbleItems.push({
      key: "live",
      role: "assistant",
      content: (
        <div>
          {liveTurn.reply
            ? <div style={{ whiteSpace: "pre-wrap" }}>{liveTurn.reply}</div>
            : <Text type="secondary">Oris is thinking…</Text>}
          {liveTurn.thoughts.length > liveTurn.steps.length && (
            <div className="step-thought" style={{ marginTop: 6 }}>
              💭 {liveTurn.thoughts[liveTurn.thoughts.length - 1]}
            </div>)}
          {liveTurn.steps.length > 0 && (
            <ThoughtChain style={{ marginTop: 8 }} items={thoughtItems(liveTurn.steps)} />)}
        </div>
      ),
    });
  }

  // Group series jobs (shared series_id) into ordered shot lists for display
  const seriesGroups = [];
  {
    const byId = new Map();
    for (const j of jobs) {
      if (!j.series_id) continue;
      if (!byId.has(j.series_id)) byId.set(j.series_id, []);
      byId.get(j.series_id).push(j);
    }
    for (const shots of byId.values()) {
      shots.sort((a, b) => a.shot_index - b.shot_index);
      seriesGroups.push(shots);
    }
  }
  const singleJobs = jobs.filter((j) => !j.series_id);
  const matchesJobFilter = (j) => {
    if (jobFilter !== "all" && j.status !== jobFilter) return false;
    if (jobModeFilter !== "all" && j.mode !== jobModeFilter) return false;
    const q = jobSearch.trim().toLowerCase();
    return !q || [j.prompt, j.model_type, j.mode, j.status].some((v) => String(v || "").toLowerCase().includes(q));
  };
  const jobCounts = jobs.reduce((acc, j) => ({ ...acc, [j.status]: (acc[j.status] || 0) + 1 }), {});
  const countLabel = (label, v) => jobCounts[v] ? `${label} (${jobCounts[v]})` : label;
  const jobModeCounts = jobs.reduce((acc, j) => { acc[j.mode] = (acc[j.mode] || 0) + 1; return acc; }, {});
  const modeCountLabel = (label, v) => jobModeCounts[v] ? `${label} (${jobModeCounts[v]})` : label;

  const sortJobs = (arr) => (jobSort === "old" ? [...arr].reverse() : arr);
  const displaySingleJobs = sortJobs(singleJobs).filter(matchesJobFilter);
  const displaySeriesGroups = sortJobs(seriesGroups.map((shots) => shots.filter(matchesJobFilter)).filter((shots) => shots.length > 0));
  const galleryItems = jobs.flatMap((j) => (j.output_names || [])
    .filter((name) => /\.(mp4|webm|mov|gif|png|jpe?g|webp)$/i.test(name))
    .map((name) => ({ job: j, name })));
  const galleryShown = galleryItems.filter(({ name }) =>
    galleryType === "all"
    || (galleryType === "video" && /\.(mp4|webm|mov|gif)$/i.test(name))
    || (galleryType === "image" && /\.(png|jpe?g|webp)$/i.test(name)));
  const galleryKey = (job, name) => `${job.id}/${name}`;
  const toggleGalleryItem = (job, name, checked) => setGallerySelected((prev) => {
    const next = new Set(prev);
    if (checked) next.add(galleryKey(job, name)); else next.delete(galleryKey(job, name));
    return next;
  });
  const selectShownGallery = () => setGallerySelected(new Set(galleryShown.map(({ job, name }) => galleryKey(job, name))));
  const clearGallerySelection = () => setGallerySelected(new Set());
  // Drop picks whose job/output disappeared (deleted job, refreshed list).
  useEffect(() => {
    setGallerySelected((prev) => {
      if (!prev.size) return prev;
      const valid = new Set(galleryItems.map(({ job, name }) => galleryKey(job, name)));
      const next = new Set([...prev].filter((k) => valid.has(k)));
      return next.size === prev.size ? prev : next;
    });
  }, [galleryItems]);
  async function downloadSelectedGallery() {
    if (!gallerySelected.size) return;
    const items = [...gallerySelected].map((k) => {
      const [job_id, ...rest] = k.split("/");
      return { job_id, name: rest.join("/") };
    });
    setGalleryZipBusy(true);
    try {
      const res = await fetch("/api/gallery/download-selected", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ items }),
      });
      if (!res.ok) throw new Error(`Download failed (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = "antwan-gallery-selected.zip"; a.click();
      URL.revokeObjectURL(url);
      const n = Number(res.headers.get("x-selected-count") || items.length);
      message.success(`Downloaded ${n} selected output(s)`);
    } catch {
      message.error("Could not download the selected outputs — try Download all ZIP");
    } finally {
      setGalleryZipBusy(false);
    }
  }

  const formatElapsed = (createdAt) => {
    const s = Math.max(0, Math.floor((Date.now() - new Date(createdAt).getTime()) / 1000));
    const m = Math.floor(s / 60); const ss = String(s % 60).padStart(2, "0");
    return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
  };
  const queuePos = {};
  jobs.filter((j) => j.status === "queued")
    .sort((a, b) => new Date(a.created_at) - new Date(b.created_at))
    .forEach((j, i) => { queuePos[j.id] = i + 1; });
  const runningCount = jobs.filter((j) => j.status === "running").length;

  // ComfyUI-style pipeline strip: honest node states derived from the
  // job's real status + progress (no invented stages).
  const pipelineSteps = (job) => {
    const p = job.progress || 0;
    const failed = job.status === "failed" || job.status === "cancelled";
    const cur = job.status === "succeeded" ? 3
      : job.status === "queued" ? 0
      : p >= 90 ? 2 : p > 0 ? 1 : 0;
    return ["Queued", "Generating", "Finishing", "Done"].map((title, i) => ({
      title,
      status: failed && i === cur ? "error"
        : job.status === "succeeded" || i < cur ? "finish"
        : i === cur ? "process" : "wait",
    }));
  };

  const jobMedia = (job) => (job.output_names || []).map((name) => {
    const url = `/api/jobs/${job.id}/files/${encodeURIComponent(name)}`;
    if (/\.(mp4|webm|mov)$/i.test(name)) return <video key={name} className="job-media" controls preload="metadata" src={url} />;
    if (/\.(gif|png|jpe?g|webp)$/i.test(name)) return <img key={name} className="job-media" alt="result" src={url} />;
    return null;
  });

  // Drawer shows the freshest polled copy of the job, not the click-time snapshot.
  const detailJob = jobDetail ? (jobs.find((j) => j.id === jobDetail.id) || jobDetail) : null;

  const paletteCommands = [
    { label: "Go to Create", hint: "tab 1", run: () => setPage("create") },
    { label: "Go to Jobs", hint: "tab 2", run: () => setPage("jobs") },
    { label: "Go to Gallery", hint: "tab 3", run: () => setPage("gallery") },
    { label: "Go to Oris chat", hint: "tab 4", run: () => setPage("agent") },
    { label: "Go to Setup", hint: "tab 5", run: () => setPage("setup") },
    { label: "Refresh jobs list", hint: "Jobs", keywords: "reload update sync", run: () => loadJobs() },
    { label: "Validate current form in WanGP", hint: "Create", keywords: "dry run preflight check settings", run: () => { setPage("create"); validateWithWangp(); } },
    { label: "Send tiny test job via Colab", hint: "Setup", keywords: "end to end e2e smoke test pipeline", run: () => { setPage("setup"); sendTestJob(); } },
    { label: "Open Colab notebook", hint: "external", keywords: "gpu wangp run all cells", run: () => window.open("https://colab.research.google.com/github/iammeandmealone/wangp/blob/arena/22a1aac7-wangp/colab/WanGP_Colab.ipynb", "_blank") },
    { label: "Attach latest output to chat", hint: "Oris", run: () => { setPage("agent"); attachLatestOutputToChat(); } },
    { label: "Export Oris chat (.md)", hint: "Oris", run: () => { if (agentMessages.length) exportTranscript(); } },
    { label: "Test Colab bridge", hint: "Setup", run: () => { setPage("setup"); testColab(); } },
    { label: "Copy Colab bridge URL", hint: "Setup", run: () => copyColabUrl() },
    { label: "Clear Create draft", hint: "Create", run: () => clearCreateDraft() },
    { label: "Keyboard shortcuts help", hint: "?", run: () => setShortcutsOpen(true) },
  ];
  const paletteShown = paletteCommands.filter((c) => {
    const q = paletteQuery.trim().toLowerCase();
    return !q || `${c.label} ${c.hint} ${c.keywords || ""}`.toLowerCase().includes(q);
  });
  const paletteActive = Math.min(paletteIndex, Math.max(0, paletteShown.length - 1));
  const runPalette = (cmd) => { setPaletteOpen(false); setPaletteQuery(""); setPaletteIndex(0); cmd.run(); };

  const mobileTabs = [
    { key: "create", label: "Create", icon: <PlusOutlined />, target: "create-panel" },
    { key: "jobs", label: "Jobs", icon: <UnorderedListOutlined />, target: "jobs-panel" },
    { key: "gallery", label: "Gallery", icon: <AppstoreOutlined />, target: "gallery-panel" },
    { key: "agent", label: "Oris", icon: <RobotOutlined />, target: "agent-panel" },
    { key: "setup", label: "Setup", icon: <SettingOutlined />, target: "credentials-panel" },
  ];
  const goToPanel = (tab) => setPage(tab.key);
  useEffect(() => { window.scrollTo({ top: 0, behavior: "smooth" }); }, [page]);

  // "?" opens shortcut help; 1-5 switch tabs. Never hijack keys while typing.
  useEffect(() => {
    const onKey = (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setPaletteIndex(0); setPaletteOpen(true); return; }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target;
      const typing = !!t && (t.isContentEditable || /INPUT|TEXTAREA|SELECT/.test(t.tagName || ""));
      if (e.key === "?" && !typing) { e.preventDefault(); setShortcutsOpen(true); return; }
      if (typing || shortcutsOpen) return;
      const pages = { "1": "create", "2": "jobs", "3": "gallery", "4": "agent", "5": "setup" };
      if (pages[e.key]) setPage(pages[e.key]);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [shortcutsOpen]);

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header className="app-header">
        <div className="header-inner">
          <div className="brand">
            <div className="brand-mark"><PlayCircleOutlined /></div>
            <div>
              <div className="brand-name">Antwan</div>
              <div className="brand-sub">AI video studio · WanGP pipeline</div>
            </div>
          </div>
          <Button className="header-ask-btn" icon={<RobotOutlined />}
            onClick={() => setPage("agent")}>
            Ask Oris
          </Button>
          <Button className="header-ask-btn" onClick={() => { setPaletteIndex(0); setPaletteOpen(true); }} title="Command palette (Ctrl/Cmd+K)">⌘K</Button>
          <Button icon={<QuestionCircleOutlined />} title="Keyboard shortcuts (?)" aria-label="Keyboard shortcuts"
            onClick={() => setShortcutsOpen(true)} />
          {health ? (
            <Space wrap size={8}>
              <span className="status-pill">
                <span className={`status-dot ${health.mode === "colab" ? "is-colab" : ""}`} />
                {health.mode === "colab" ? "Colab GPU · AI" : "WanGP · AI"}
              </span>
              {health.wangp_found
                ? <Tag className="header-wangp-tag" color="geekblue">WanGP ready</Tag>
                : <Tag className="header-wangp-tag" color="error">WanGP not found</Tag>}
            </Space>
          ) : (
            <span className="status-pill"><span className="status-dot warn" />Connecting…</span>
          )}
        </div>
        <div className="console-strip" aria-hidden="true">
          <div className="console-strip-inner">
            <span>~/antwan$ pipeline={health?.mode || "…"} · {runningCount} running · {health?.queue?.counts?.queued || 0} queued · wangp {health ? (health.wangp_found ? "ready" : "not found") : "…"}</span>
            <span className="console-strip-right">antwan studio<span className="console-cursor" /></span>
          </div>
        </div>
      </Header>

      <Content className="app-content"><div className="page-wrap">
        <Tabs
            className="page-tabs"
            activeKey={page}
            onChange={setPage}
            destroyInactiveTabPane={false}
            size="large"
            items={[
              {
                key: "create", icon: <PlusOutlined />, label: "Create",
                children: (<Row gutter={[16, 16]} align="top">
<>
              <Col id="create-panel" className="anchor-section" xs={24} lg={12}>
<Card className="section-card" title="Create a job">
              {health?.mode === "colab" && credStatus && !credStatus.colab_url_set ? (
                <div className="quickstart-box" role="region" aria-label="Connect GPU checklist">
                  <div className="quickstart-title">Quick start — connect your GPU</div>
                  <div className="quickstart-sub">No GPU is connected yet. Finish these steps once to start generating AI videos:</div>
                  <ol className="quickstart-steps">
                    <li>Open and run the <strong>Colab notebook</strong> (all cells, including Ollama if you want Oris chat).</li>
                    <li>Copy the printed bridge URL &amp; token into <strong>Setup</strong> and click Save.</li>
                    <li>Return here and click <strong>{submitLabel}</strong>.</li>
                  </ol>
                  <Space wrap size="small">
                    <Button type="primary" size="small" onClick={() => setPage("setup")}>Go to Setup</Button>
                    <Button size="small" href="https://colab.research.google.com/github/iammeandmealone/wangp/blob/arena/22a1aac7-wangp/colab/WanGP_Colab.ipynb" target="_blank" rel="noreferrer">Open Colab notebook</Button>
                  </Space>
                </div>
              ) : null}
              <Form layout="vertical" onFinish={submitJob}>
                <div className="form-section-title">01 · Choose what to make</div>
                <Form.Item label="Template — one-tap starter (optional)" tooltip="Same named templates Oris uses in chat. Picking one fills mode, model, resolution, length and steps — change anything after.">
                  <Select value={templateName || undefined} onChange={applyTemplate} allowClear
                    placeholder="Choose a template…"
                    options={templates.map((t) => ({ value: t.name, label: `${t.name} — ${t.model_type}` }))} />
                </Form.Item>
                <Form.Item label="Mode — what are we making?">
                  <Segmented className="mode-segmented" block size="large" value={mode} onChange={setMode} options={MODE_OPTIONS} />
                  <Text type="secondary" style={{ display: "block", marginTop: 6 }}>{MODE_HELP[mode]}</Text>
                </Form.Item>

                <div className="form-section-title">02 · Describe your video</div>
                <Form.Item label={
                  mode === "video_recreate" ? "Prompt — describe the change (motion/camera come from the reference video)"
                    : mode === "image_to_video" ? "Prompt — describe the motion"
                    : "Prompt — describe the video"
                }>
                  <Input.TextArea rows={3} value={prompt} onChange={(e) => setPrompt(e.target.value)}
                    onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter") e.currentTarget.form?.requestSubmit(); }}
                    placeholder={mode === "image_to_video"
                        ? "e.g. She turns and smiles at the camera, slow push-in, hair blowing in the wind…"
                        : mode === "video_recreate"
                          ? "e.g. Same motion and camera, but a rainy neon Tokyo street at night, cinematic…"
                          : "e.g. A cat walking on the moon, slow cinematic push-in…"} />
                </Form.Item>
                <Form.Item label="Negative prompt (optional)">
                  <Input value={negativePrompt} onChange={(e) => setNegativePrompt(e.target.value)} placeholder="blurry, deformed…" />
                </Form.Item>

                <div className="form-section-title">03 · Add media</div>
                {mode === "image_to_video" && (
                  <>
                    <Form.Item label="Start image — first frame" required>
                      {mediaSlot(startImage, setStartImage, "Upload start image", "image/*")}
                    </Form.Item>
                    <Form.Item label="End image — last frame (optional)">
                      {mediaSlot(endImage, setEndImage, "Upload end image", "image/*")}
                    </Form.Item>
                  </>
                )}
                {mode === "video_recreate" && (
                  <>
                    <Form.Item label="Reference video — motion/camera guide" required>
                      {mediaSlot(refVideo, setRefVideo, "Upload reference video", "video/*")}
                    </Form.Item>
                    <Form.Item label="Reference images (optional)">
                      {multiSlot(refImages, setRefImages, "Add reference images", "image/*")}
                    </Form.Item>
                  </>
                )}
                {mode === "text_to_video" && (
                  <Form.Item label="Reference image (optional)">
                    {mediaSlot(startImage, setStartImage, "Upload reference image", "image/*")}
                  </Form.Item>
                )}

                <Collapse style={{ marginBottom: 16 }} items={[{
                  key: "adv",
                  label: `Advanced — ${resolution === "720x1280" ? "Vertical" : resolution === "1024x1024" ? "Square" : resolution === "1280x720" ? "HD" : "Landscape"} · ≈ ${((Number(videoLength) || 0) / 24).toFixed(0)}s · ${steps <= 10 ? "Fast" : steps <= 22 ? "Balanced" : "Best"}`,
                  children: (<>
                    <Space direction="vertical" size="middle" style={{ width: "100%", marginBottom: 16 }}>
                      <div>
                        <Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>Shape</Text>
                        <Segmented block value={["832x480", "1280x720", "720x1280", "1024x1024"].includes(resolution) ? resolution : undefined}
                          onChange={setResolution}
                          options={[
                            { label: "Landscape", value: "832x480" },
                            { label: "HD 720p", value: "1280x720" },
                            { label: "Vertical", value: "720x1280" },
                            { label: "Square", value: "1024x1024" },
                          ]} />
                      </div>
                      <div>
                        <Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>Length</Text>
                        <Segmented block value={videoLength <= 81 ? 73 : videoLength <= 150 ? 121 : 193}
                          onChange={(v) => setVideoLength(v)}
                          options={[
                            { label: "Short (~3s)", value: 73 },
                            { label: "Standard (~5s)", value: 121 },
                            { label: "Long (~8s)", value: 193 },
                          ]} />
                      </div>
                      <div>
                        <Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>Quality</Text>
                        <Segmented block value={steps <= 10 ? 8 : steps <= 22 ? 20 : 30}
                          onChange={(v) => setSteps(v)}
                          options={[
                            { label: "Fast", value: 8 },
                            { label: "Balanced", value: 20 },
                            { label: "Best", value: 30 },
                          ]} />
                      </div>
                    </Space>
                    <Row gutter={12}>
                      <Col xs={24} md={12}>
                        <Form.Item label="Model type (WanGP id)" tooltip="Official ids from WanGP docs/MODELS.md — type freely or pick.">
                          <AutoComplete value={modelType} onChange={setModelType} allowClear
                            placeholder="bernini / vace_14B / t2v_2_2 …"
                            options={models.filter((m) => m.model_type).map((m) => ({ value: m.model_type, label: `${m.model_type} — ${m.name}` }))} />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={12}>
                        <Form.Item label="Exact resolution">
                          <Select value={resolution} onChange={setResolution} options={[
                            "832x480", "1280x720", "720x1280", "1024x1024", "640x360",
                          ].map((v) => ({ value: v, label: v }))} />
                        </Form.Item>
                      </Col>
                      <Col xs={12} md={8}>
                        <Form.Item label="Frames" extra={"≈ " + ((Number(videoLength) || 0) / 24).toFixed(1) + "s at 24fps"}>
                          <InputNumber min={1} max={2000} value={videoLength} onChange={setVideoLength} style={{ width: "100%" }} />
                        </Form.Item>
                      </Col>
                      <Col xs={12} md={8}>
                        <Form.Item label="Steps">
                          <InputNumber min={1} max={200} value={steps} onChange={setSteps} style={{ width: "100%" }} />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={8}>
                        <Form.Item label="Seed (-1 = random)">
                          <Space.Compact style={{ width: "100%" }}>
                            <InputNumber value={seed} onChange={setSeed} style={{ width: "100%" }} />
                            <Button onClick={() => setSeed(Math.floor(Math.random() * 1000000000))} icon={<ReloadOutlined />} title="Random seed" aria-label="Random seed" />
                          </Space.Compact>
                        </Form.Item>
                      </Col>
                    </Row>
                    <Input.TextArea rows={4} value={settingsText} onChange={(e) => setSettingsText(e.target.value)}
                      placeholder='Official keys (docs/SETTINGS.md), e.g. {"video_prompt_type":"V","denoising_strength":0.8} — these override the fields above.' />
                    {settingsJsonState && (settingsJsonState.ok
                      ? <Text type="success" style={{ display: "block", marginTop: 6, fontSize: 12.5 }}>Valid JSON — merged over the fields above.</Text>
                      : <Text type="danger" style={{ display: "block", marginTop: 6, fontSize: 12.5 }}>{settingsJsonState.msg}</Text>)}
                    {settingsJsonState?.ok && settingsJsonState.applyable && (
                      <Button size="small" style={{ marginTop: 6 }} onClick={applySettingsJson}>
                        Apply settings JSON to form (mode / prompt / model / …)
                      </Button>)}
                    <Form.Item label="API key (only if the server requires it)" style={{ marginTop: 14, marginBottom: 0 }}>
                      <Input.Password value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="optional" />
                    </Form.Item>
                  </>),
                }]} style={{ marginBottom: 16 }} />

                {formError && <Alert type="error" message={formError} showIcon style={{ marginBottom: 12 }} />}
                <div className="form-actions">
                  <Button className="submit-btn" type="primary" htmlType="submit" size="large" loading={submitting} icon={<SendOutlined />} title="Ctrl/Cmd + Enter">
                    {submitLabel}
                  </Button>
                  <Button className="validate-btn" icon={<ExperimentOutlined />} loading={wangpValidating} onClick={validateWithWangp}>
                    Validate in WanGP
                  </Button>
                </div>
                <div style={{ marginTop: 8 }}>
                  <Text type="secondary" style={{ fontSize: 12.5 }}>Draft autosaves in this browser only — attached files are not saved.</Text>{" "}
                  <Button type="link" size="small" danger onClick={clearCreateDraft} style={{ paddingInline: 0 }}>Clear draft</Button>
                </div>
                {wangpResult && (
                  <>
                    <Alert
                      type={wangpResult.valid ? "success" : "error"}
                      showIcon
                      style={{ marginTop: 12 }}
                      message={wangpResult.valid
                        ? "Real WanGP dry-run: [OK] — these settings are accepted by the downloaded WanGP."
                        : "Real WanGP dry-run did not pass — see the output below."}
                    />
                    {wangpResult.output && (
                      <pre className="tool-detail" style={{ maxHeight: 180, overflow: "auto", marginTop: 8 }}>
                        {wangpResult.output}
                      </pre>
                    )}
                  </>
                )}
              </Form>
            </Card>
              </Col>
              <Col xs={24} lg={12} className="create-side">
<Card className="section-card"
              title={<Space><FolderOpenOutlined /> WanGP checkout</Space>}
              extra={wangpInfo ? <Tag color={wangpInfo.present ? "success" : "error"}>{wangpInfo.present ? "Ready" : "Missing"}</Tag> : <Tag>checking…</Tag>}
              
            >
              {wangpInfo ? (
                <>
                  <Paragraph type="secondary" style={{ marginBottom: 12 }}>
                    The downloaded WanGP checkout used for <Text code>cli</Text>/<Text code>api</Text> generation and
                    real dry-run validation. Current mode: <Text code>{wangpInfo.mode}</Text> — generation is always
                    WanGP AI (on a GPU here, or your Colab GPU via the bridge).
                  </Paragraph>
                  <div className="pipeline-quick">
                    <Text className="pipeline-quick-label">Pipeline mode — WanGP core</Text>
                    <Select value={credMode} onChange={setCredMode} style={{ width: "100%" }} options={[
                      { value: "cli", label: "cli — downloaded WanGP on this machine (GPU)" },
                      { value: "api", label: "api — WanGP in-process (GPU)" },
                      { value: "colab", label: "colab — WanGP on your Colab GPU (URL + token in Credentials)" },
                    ]} />
                    <Space wrap style={{ marginTop: 10 }}>
                      <Button type="primary" size="small" loading={credSaving} onClick={saveCredentials}>Save pipeline mode</Button>
                      <Text type="secondary">Applies to new jobs immediately — no restart.</Text>
                    </Space>
                  </div>
                  <Descriptions size="small" column={1} items={[
                    { key: "status", label: "Status", children: wangpInfo.present ? "Downloaded — wgp.py found" : `Missing — clone WanGP to ${wangpInfo.root} or set WANGP_ROOT` },
                    { key: "root", label: "Checkout", children: <Text code>{wangpInfo.root}</Text> },
                    { key: "commit", label: "Commit", children: wangpInfo.commit || "—" },
                    { key: "python", label: "Dry-run Python", children: <Text code>{wangpInfo.python}</Text> },
                    { key: "contents", label: "Contents", children: Object.entries(wangpInfo.counts || {}).map(([k, v]) => `${k}: ${v}`).join(" · ") },
                    { key: "docs", label: "Docs/deps", children: `requirements.txt ${wangpInfo.has_requirements ? "✓" : "✗"} · docs/MODELS.md ${wangpInfo.has_models_doc ? "✓" : "✗"} · docs/SETTINGS.md ${wangpInfo.has_settings_doc ? "✓" : "✗"}` },
                  ]} />
                  <Button type="default" block icon={<ExperimentOutlined />} loading={wangpValidating}
                    onClick={validateWithWangp} style={{ marginTop: 12 }}>
                    Validate current form in real WanGP (dry-run)
                  </Button>
                  {wangpResult && (
                    <>
                      <Alert
                        type={wangpResult.valid ? "success" : "error"}
                        showIcon
                        style={{ marginTop: 12 }}
                        message={wangpResult.valid
                          ? "Real WanGP dry-run: [OK] — these settings are accepted by the downloaded WanGP."
                          : "Real WanGP dry-run did not pass — see the output below."}
                      />
                      {wangpResult.output && (
                        <pre className="tool-detail" style={{ maxHeight: 240, overflow: "auto", marginTop: 8 }}>
                          {wangpResult.output}
                        </pre>
                      )}
                    </>
                  )}
                </>
              ) : (
                <Text type="secondary">Checking the downloaded WanGP checkout…</Text>
              )}
            </Card>
              </Col>
            </>
        </Row>),
              },
              {
                key: "jobs", icon: <UnorderedListOutlined />,
                label: `Jobs${jobs.length ? ` · ${jobs.length}` : ""}`,
                children: (<Row gutter={[16, 16]} align="top">
<Col id="jobs-panel" className="anchor-section" xs={24} span={24}>
            <Card className="section-card" title={<Space>Jobs<Tag>{jobs.length}</Tag>{runningCount > 0 && <Tag color="processing">{runningCount} running</Tag>}</Space>}
              extra={<Button size="small" icon={<ReloadOutlined />} onClick={loadJobs}>Refresh</Button>}>
              <Text className="card-sub">One job runs at a time — progress updates automatically.</Text>
              <Space wrap className="jobs-toolbar">
                <Segmented value={jobFilter} onChange={setJobFilter} options={[
                  { label: `All (${jobs.length})`, value: "all" },
                  { label: countLabel("Queued", "queued"), value: "queued" },
                  { label: countLabel("Running", "running"), value: "running" },
                  { label: countLabel("Succeeded", "succeeded"), value: "succeeded" },
                  { label: countLabel("Failed", "failed"), value: "failed" },
                  { label: countLabel("Cancelled", "cancelled"), value: "cancelled" },
                ]} />
                <Input allowClear prefix={<SearchOutlined />} placeholder="Search jobs…" value={jobSearch}
                  onChange={(e) => setJobSearch(e.target.value)} style={{ width: 220 }} />
                <Select value={jobModeFilter} onChange={setJobModeFilter} style={{ width: 175 }}
                  aria-label="Filter by mode"
                  options={[{ label: `All modes (${jobs.length})`, value: "all" },
                    ...MODE_OPTIONS.map((o) => ({ label: modeCountLabel(o.label, o.value), value: o.value }))]} />
                <Segmented value={jobSort} onChange={setJobSort} options={[
                  { label: "Newest first", value: "new" },
                  { label: "Oldest first", value: "old" },
                ]} />
              </Space>
              {jobs.length === 0 ? (
                <Empty className="empty-state" description="No jobs yet — your creations will appear here.">
                  <Button type="primary" onClick={() => setPage("create")}>Create your first video</Button>
                </Empty>
              ) : displaySingleJobs.length === 0 && displaySeriesGroups.length === 0 ? (
                <Empty className="empty-state" description="No jobs match this filter or search.">
                  <Button onClick={() => { setJobFilter("all"); setJobSearch(""); setJobModeFilter("all"); }}>Clear filter &amp; search</Button>
                </Empty>
              ) : (
                <>
                  {displaySeriesGroups.map((shots) => (
                    <Card className="job-card" key={shots[0].series_id} size="small" style={{ marginTop: 12 }}
                      title={<Space><span>Series — {shots[0].series_title || "untitled"}</span>
                        <Tag color="purple">{shots.filter((j) => j.status === "succeeded").length}/{shots.length} done</Tag></Space>}>
                      <Row gutter={[12, 12]}>
                        {shots.map((job) => (
                          <Col key={job.id} xs={24} md={12}>
                            <Card className="job-card" size="small" title={<Space><Tag>Shot {job.shot_index + 1}</Tag><Tag color={STATUS_COLORS[job.status]}>{job.status}</Tag></Space>}>
                              <Paragraph className="prompt-text" ellipsis={{ rows: 2 }} style={{ marginBottom: 4 }}>{job.prompt}</Paragraph>
                              {["running", "queued"].includes(job.status) && <Progress percent={job.progress} status="active" />}
                              {job.error && <Alert type="error" showIcon message={<span className="job-error" title={job.error}>{job.error}</span>} />}
                              {jobMedia(job)}
                              <Space wrap style={{ marginTop: 8 }}>
                                <Button size="small" icon={<EyeOutlined />} onClick={() => setJobDetail(job)}>Details</Button>
                                <Button size="small" onClick={() => reuseJob(job)}>Reuse settings</Button>
<Button size="small" onClick={() => copyJobSettings(job)}>Copy settings</Button>
                                {(job.output_names || []).length > 0 && (
                                  <Button size="small" onClick={() => openInGallery(job, job.output_names[0])}>View in Gallery</Button>
                                )}
                                {(job.output_names || []).map((name, i) => (
                                  <Button key={name} size="small" icon={<DownloadOutlined />} title={name}
                                    href={`/api/jobs/${job.id}/files/${encodeURIComponent(name)}`} download>{name.split(".").pop().toUpperCase()}{(job.output_names || []).length > 1 ? ` ${i + 1}` : ""}</Button>
                                ))}
                                {(job.output_names || []).length > 1 && (
                                  <Button size="small" icon={<DownloadOutlined />} href={`/api/jobs/${job.id}/download-all`} download>Download all (.zip)</Button>
                                )}
                                {["running", "queued"].includes(job.status) && (
                                  <Button size="small" danger onClick={() => jobAction(job, "cancel")}>Cancel</Button>
                                )}
                                {["failed", "cancelled", "succeeded"].includes(job.status) && (
                                  <Button size="small" onClick={() => jobAction(job, "retry")}>Retry</Button>
                                )}
                                {job.status !== "running" && job.status !== "queued" && (
                                  <Popconfirm title="Delete this shot and its files?" onConfirm={() => jobAction(job, "delete")}>
                                    <Button size="small" danger icon={<DeleteOutlined />}>Delete</Button>
                                  </Popconfirm>
                                )}
                              </Space>
                            </Card>
                          </Col>
                        ))}
                      </Row>
                    </Card>
                  ))}
                  <Row gutter={[16, 16]} style={{ marginTop: 12 }}>
                  {displaySingleJobs.map((job) => (
                <Col key={job.id} xs={24} xl={12}>
                <Card className="job-card" size="small" style={{ height: "100%" }}
                  title={<Space><span>{MODE_OPTIONS.find((o) => o.value === job.mode)?.label || job.mode}</span><Tag color={STATUS_COLORS[job.status]}>{job.status}{["running", "queued"].includes(job.status) ? ` · ${job.progress}%` : ""}</Tag></Space>}>
                  <Paragraph className="prompt-text" style={{ marginBottom: 6 }}>{job.prompt || "(no prompt)"}</Paragraph>
                  <Descriptions size="small" column={1} items={[
                    { key: "meta", label: "Details", children: `${job.model_type || "model: —"} · ${job.resolution} · ${job.video_length}f · ${job.num_inference_steps} steps · seed ${job.seed}` },
                    { key: "stage", label: "Stage", children: `${job.stage || ""} · ${new Date(job.created_at).toLocaleString()}${job.status === "running" ? ` · ${formatElapsed(job.created_at)} elapsed` : ""}${job.status === "queued" && queuePos[job.id] ? ` · position ${queuePos[job.id]} in queue` : ""}${job.input_names?.length ? ` · input: ${job.input_names.join(", ")}` : ""}` },
                  ]} />
                  {["running", "queued"].includes(job.status) && <Progress percent={job.progress} status="active" style={{ marginTop: 8 }} />}
                  <Steps size="small" style={{ marginTop: 10 }} items={pipelineSteps(job)} />
                  {job.error && <Alert type="error" showIcon style={{ marginTop: 8 }} message={<span className="job-error" title={job.error}>{job.error}</span>} />}
                  {(job.output_names || []).map((name) => {
                    const url = `/api/jobs/${job.id}/files/${encodeURIComponent(name)}`;
                    if (/\.(mp4|webm|mov)$/i.test(name)) return <video key={name} className="job-media" controls preload="metadata" src={url} />;
                    if (/\.(gif|png|jpe?g|webp)$/i.test(name)) return <img key={name} className="job-media" alt="result" src={url} />;
                    return null;
                  })}
                  <Space wrap style={{ marginTop: 10 }}>
                    <Button size="small" icon={<EyeOutlined />} onClick={() => setJobDetail(job)}>Details</Button>
                    <Button size="small" onClick={() => reuseJob(job)}>Reuse settings</Button>
<Button size="small" onClick={() => copyJobSettings(job)}>Copy settings</Button>
                    {(job.output_names || []).length > 0 && (
                      <Button size="small" onClick={() => openInGallery(job, job.output_names[0])}>View in Gallery</Button>
                    )}
                    {(job.output_names || []).map((name, i) => (
                      <Button key={name} size="small" icon={<DownloadOutlined />} title={name}
                        href={`/api/jobs/${job.id}/files/${encodeURIComponent(name)}`} download>{name.split(".").pop().toUpperCase()}{(job.output_names || []).length > 1 ? ` ${i + 1}` : ""}</Button>
                    ))}
                    {(job.output_names || []).length > 1 && (
                      <Button size="small" icon={<DownloadOutlined />} href={`/api/jobs/${job.id}/download-all`} download>Download all (.zip)</Button>
                    )}
                    {["running", "queued"].includes(job.status) && (
                      <Button size="small" danger onClick={() => jobAction(job, "cancel")}>Cancel</Button>
                    )}
                    {["failed", "cancelled", "succeeded"].includes(job.status) && (
                      <Button size="small" onClick={() => jobAction(job, "retry")}>Retry</Button>
                    )}
                    {job.status !== "running" && job.status !== "queued" && (
                      <Popconfirm title="Delete this job and its files?" onConfirm={() => jobAction(job, "delete")}>
                        <Button size="small" danger icon={<DeleteOutlined />}>Delete</Button>
                      </Popconfirm>
                    )}
                  </Space>
                </Card>
                </Col>
                  ))}
                  </Row>
                </>
              )}
            </Card>
          </Col>
        </Row>),
              },
              {
                key: "gallery", icon: <AppstoreOutlined />,
                label: `Gallery${galleryItems.length ? ` · ${galleryItems.length}` : ""}`,
                children: (<Row gutter={[16, 16]} align="top">
                  <Col span={24}>
                    <Card className="section-card" title="Gallery" extra={(
                        <Space wrap>
                          <Segmented size="small" value={galleryType} onChange={setGalleryType}
                            options={[{ label: "All", value: "all" }, { label: "Videos", value: "video" }, { label: "Images", value: "image" }]} />
                          <Tag>{galleryShown.length} outputs</Tag>
                          {galleryItems.length > 0 && (
                            <Button size="small" icon={<DownloadOutlined />} href="/api/gallery/download-all" download>
                              Download all ZIP
                            </Button>)}
                          {galleryItems.length > 0 && (<>
                            <Button size="small" onClick={selectShownGallery}>Select shown</Button>
                            <Button size="small" icon={<DownloadOutlined />} disabled={!gallerySelected.size}
                              loading={galleryZipBusy} onClick={downloadSelectedGallery}>
                              ZIP selected{gallerySelected.size ? ` (${gallerySelected.size})` : ""}
                            </Button>
                            {gallerySelected.size > 0 && (
                              <Button size="small" type="link" onClick={clearGallerySelection}>Clear</Button>
                            )}
                          </>)}
                        </Space>)}>
                      {galleryItems.length === 0 ? (
                        <Empty className="empty-state" description="No outputs yet — finished jobs will appear here.">
                          <Button type="primary" onClick={() => setPage("create")}>Make something</Button>
                        </Empty>
                      ) : galleryShown.length === 0 ? (
                        <Empty className="empty-state" description={`No ${galleryType === "video" ? "videos" : "images"} yet.`} />
                      ) : (
                        <div className="gallery-grid">
                          {galleryShown.map(({ job, name }) => {
                            const url = `/api/jobs/${job.id}/files/${encodeURIComponent(name)}`;
                            const key = galleryKey(job, name);
                            return (
                              <div className="gallery-tile" key={key}>
                                <Card size="small" className="job-card gallery-card" hoverable>
                                  <div onClick={() => setLightbox({ job, name })} title="Click to view" style={{ cursor: "zoom-in" }}>
                                    {/\.(mp4|webm|mov)$/i.test(name)
                                      ? <video className="job-media gallery-media" controls preload="metadata" src={url} />
                                      : <img className="job-media gallery-media" alt={name} src={url} />}
                                  </div>
                                  <Paragraph className="gallery-caption" ellipsis={{ rows: 2 }}>{job.prompt || name}</Paragraph>
                                  <div style={{ marginBottom: 8 }}>
                                    <Checkbox checked={gallerySelected.has(key)} onChange={(e) => toggleGalleryItem(job, name, e.target.checked)}>
                                      Select for ZIP
                                    </Checkbox>
                                  </div>
                                  <Space wrap>
                                    <Button size="small" href={url} target="_blank">Open</Button>
                                    <Button size="small" icon={<DownloadOutlined />} href={url} download>Download</Button>
                                    <Button size="small" onClick={() => reuseJob(job)}>Reuse settings</Button>
<Button size="small" onClick={() => copyJobSettings(job)}>Copy settings</Button>
                                  </Space>
                                </Card>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </Card>
                    <Modal open={!!lightbox} onCancel={() => setLightbox(null)} footer={null} width={880}
                      destroyOnClose title={lightbox ? (lightbox.job.prompt || lightbox.name) : ""}>
                      {lightbox && (() => {
                        const url = `/api/jobs/${lightbox.job.id}/files/${encodeURIComponent(lightbox.name)}`;
                        const isVid = /\.(mp4|webm|mov|gif)$/i.test(lightbox.name);
                        return (<>
                          {isVid
                            ? <video src={url} controls autoPlay className="lightbox-media" />
                            : <img src={url} alt={lightbox.name} className="lightbox-media" />}
                          <Space wrap style={{ marginTop: 12 }}>
                            <Button href={url} target="_blank">Open original</Button>
                            <Button icon={<DownloadOutlined />} href={url} download>Download</Button>
                            <Button onClick={() => { reuseJob(lightbox.job); setLightbox(null); }}>Reuse settings</Button>
                            <Button loading={usingGalleryItem} onClick={() => useGalleryItemInCreate(lightbox.job, lightbox.name)}>
                              {/\.(mp4|webm|mov)$/i.test(lightbox.name) ? "Use as guide video" : "Use in Create"}
                            </Button>
                          </Space>
                          <div style={{ marginTop: 8 }}>
                            <Text type="secondary">{lightbox.name} · {lightbox.job.mode} · {lightbox.job.model_type || "default model"}</Text>
                          </div>
                        </>);
                      })()}
                    </Modal>
                  </Col>
                </Row>),
              },
              {
                key: "agent", icon: <RobotOutlined />, label: "Oris",
                children: (<Row gutter={[16, 16]} align="top">
<Col id="agent-panel" className="anchor-section" span={24}>
            <Card className="section-card" title={<Space><RobotOutlined /> Oris</Space>}
              extra={(
                <Space>
                  <Tag color={agent.planner?.startsWith?.("llm") ? "processing" : "default"}>
                    {agent.planner?.startsWith?.("llm") ? `LLM · ${agent.model}` : "Local planner"}
                  </Tag>
                  <Button size="small" icon={<PaperClipOutlined />} loading={attachingLatest} disabled={attachingLatest}
                    onClick={attachLatestOutputToChat} title="Attach the newest job output to your next message">
                    Attach latest output
                  </Button>
                  <Button size="small" icon={<DownloadOutlined />} disabled={!agentMessages.length} onClick={exportTranscript}>
                    Export chat
                  </Button>
                </Space>)}>
              <Paragraph type="secondary" style={{ marginBottom: 12 }}>
                Tell <strong>Oris</strong> (the model inside Antwan) what you want in plain words — a single video or a
                whole series. Attach media, or refer to a past result (“the previous video”, “the frame at 2 seconds”).
              </Paragraph>
              <Space wrap style={{ marginBottom: 12 }}>
                <Text type="secondary">Try:</Text>
                <Tag color="blue" style={{ cursor: "pointer" }} onClick={() => setAgentInput("What templates do you have?")}>Discover model / template</Tag>
                <Tag color="geekblue" style={{ cursor: "pointer" }} onClick={() => setAgentInput("Validate settings for a neon street video")}>Validate (preflight)</Tag>
                <Tag color="purple" style={{ cursor: "pointer" }} onClick={() => setAgentInput("Make a video of a cat walking on the moon, 5 seconds")}>Generate</Tag>
                <Tag color="cyan" style={{ cursor: "pointer" }} onClick={() => setAgentInput("Inspect the latest result")}>Inspect result</Tag>
                <Tag color="magenta" style={{ cursor: "pointer" }} onClick={() => setAgentInput("Regenerate it with a new seed")}>Regenerate / refine here</Tag>
              </Space>

              {/* Simple UI: one video, or a whole series */}
              <Segmented className="mode-segmented"
                size="large" value={agentMode} onChange={setAgentMode}
                options={[
                  { label: "Single video", value: "single", icon: <VideoCameraOutlined /> },
                  { label: "Series · multi-shot", value: "series", icon: <AppstoreOutlined /> },
                ]}
                style={{ marginBottom: 16 }}
              />
              {agentMode === "series" && (
                <Card className="series-card" size="small" title="Make a series">
                  <Row gutter={12} align="bottom">
                    <Col xs={24} lg={10}>
                      <Text strong>Series topic</Text>
                      <Input value={seriesTopic} onChange={(e) => setSeriesTopic(e.target.value)}
                        placeholder="e.g. a robot learning to surf" style={{ marginTop: 6 }} />
                    </Col>
                    <Col xs={12} lg={3}>
                      <Text strong>Shots</Text>
                      <div style={{ marginTop: 6 }}>
                        <Segmented value={seriesShots} onChange={setSeriesShots}
                          options={[2, 3, 4, 5, 6, 8].map((n) => ({ label: String(n), value: n }))} />
                      </div>
                    </Col>
                    <Col xs={12} lg={5}>
                      <Text strong>Keep consistent (style)</Text>
                      <Input value={seriesStyle} onChange={(e) => setSeriesStyle(e.target.value)}
                        placeholder="same character, same cinematic style" style={{ marginTop: 6 }} />
                    </Col>
                    <Col xs={24} lg={6}>
                      <Space wrap>
                        <Upload multiple accept="video/*,image/*,audio/*" showUploadList={false}
                          beforeUpload={(file) => { setSeriesFiles((prev) => [...prev, file]); return false; }}>
                          <Button icon={<PaperClipOutlined />}>Attach reference (optional)</Button>
                        </Upload>
                        <Button type="primary" icon={<AppstoreOutlined />} loading={seriesBusy} onClick={generateSeries}>
                          Generate series
                        </Button>
                      </Space>
                    </Col>
                  </Row>
                  {seriesFiles.length > 0 && (
                    <Space wrap style={{ marginTop: 8 }}>
                      {seriesFiles.map((f, i) => (
                        <Tag key={f.name + i} closable onClose={() => setSeriesFiles(seriesFiles.filter((_, x) => x !== i))}>{f.name}</Tag>
                      ))}
                    </Space>
                  )}
                  <Paragraph type="secondary" style={{ margin: "10px 0 0" }}>
                    Series template (from Create): <b>{MODE_OPTIONS.find((o) => o.value === mode)?.label || mode}</b> · {modelType || "default model"} · {resolution} · {videoLength} frames · {steps} steps
                    {mode === "video_recreate" && " — Recreate needs an attached reference video above."}
                    {" "}Shots queue one-by-one and appear grouped under <b>Jobs → Series</b>. Or just chat: <i>“Make a series of 4 videos about…”</i>
                  </Paragraph>
                  {seriesError && <Alert type="error" message={seriesError} showIcon style={{ marginTop: 10 }} />}
                </Card>
              )}

              <Row gutter={16} align="top">
                <Col xs={24} lg={6} className="agent-side">
                  <Space style={{ marginBottom: 8 }}>
                    <Button icon={<PlusOutlined />} onClick={newSession}>New chat</Button>
                    <Popconfirm title="Delete this chat?" onConfirm={deleteSession} disabled={!sessionId}>
                      <Button danger icon={<DeleteOutlined />} disabled={!sessionId}>Delete</Button>
                    </Popconfirm>
                  </Space>
                  <div className="conversations-box">{sessions.length > 0 ? (
                    <Conversations
                      items={sessions.map((s) => ({ key: s.id, label: s.title || "Untitled chat" }))}
                      activeKey={sessionId || undefined}
                      onActiveChange={(key) => setSessionId(key)}
                    />
                  ) : <Empty description="No chats yet" />}</div>
                </Col>

                <Col xs={24} lg={18}>
                  {agentError && <Alert type="error" message={agentError} showIcon style={{ marginBottom: 8 }} />}
                  {agentMessages.length === 0 ? (
                    <Welcome icon={<RobotOutlined style={{ fontSize: 32 }} />}
                      title="Hi, I'm Oris — Antwan's model" description="Describe a video to make or recreate — or pick a quick action:" />
                  ) : (
                    <div className="agent-chat-box">
                      <Bubble.List
                        role={{
                          user: { placement: "end", avatar: <UserOutlined /> },
                          assistant: { placement: "start", avatar: <RobotOutlined /> },
                        }}
                        items={bubbleItems}
                      />
                    </div>
                  )}
                  {agentMessages.length === 0 && (
                    <Prompts style={{ margin: "12px 0" }}
                      items={[
                        { key: "make", icon: <SendOutlined />, label: "Make a video", description: "cat on the moon, 5 seconds" },
                        { key: "plan", icon: <SyncOutlined />, label: "Plan 3 shots", description: "storyboard for a coffee ad" },
                        { key: "recreate", icon: <ReloadOutlined />, label: "Recreate attached video", description: "same motion, neon night" },
                        { key: "check", icon: <RobotOutlined />, label: "Check latest job", description: "status report" },
                        { key: "templates", icon: <ExperimentOutlined />, label: "Show templates", description: "model templates + this chat's default" },
                        { key: "series", icon: <AppstoreOutlined />, label: "Make a series", description: "4 videos, one robot surfer" },
                      ]}
                      onItemClick={(info) => {
                        const q = {
                          make: "Make a video of a cat walking on the moon, 5 seconds",
                          plan: "Plan a 3-shot storyboard for an ad about a coffee brand",
                          recreate: "Recreate the previous video: same motion and camera, but rainy neon street at night",
                          templates: "What templates do you have?",
                          check: "Check latest job",
                          series: "Make a series of 4 videos about a robot learning to surf",
                        }[info?.data?.key];
                        if (q) { setAgentInput(q); if (info?.data?.key === "series") setAgentMode("series"); }
                      }} />
                  )}

                  {agentFiles.length > 0 && (
                    <Space wrap style={{ marginBottom: 8 }}>
                      {agentFiles.map((f, i) => (
                        <Tag key={f.name + i} closable onClose={() => setAgentFiles(agentFiles.filter((_, x) => x !== i))}>
                          {f.name}
                        </Tag>
                      ))}
                    </Space>
                  )}
                  <div style={{ marginBottom: 8 }}>
                    <Segmented size="small" value={agentProfile} onChange={setAgentProfile}
                      options={[{ label: "Chat", value: "general" },
                                { label: "Read-only", value: "media" },
                                { label: "Creator", value: "creator" }]} />
                    <Text type="secondary" style={{ marginLeft: 8, fontSize: 12 }}>
                      Read-only plans &amp; inspects without queuing videos.
                    </Text>
                  </div>
                  <Sender
                    value={agentInput}
                    onChange={setAgentInput}
                    onSubmit={(text) => sendToAgent(text)}
                    onCancel={() => streamAbortRef.current?.abort()}
                    loading={agentSending}
                    placeholder="e.g. Recreate the previous video as neon… / Make a vertical 5-second video of a surfer… (attach media, or refer to a past result)"
                    prefix={
                      <Upload multiple accept="video/*,image/*,audio/*" showUploadList={false}
                        beforeUpload={(file) => { setAgentFiles((prev) => [...prev, file]); return false; }}>
                        <Button type="text" icon={<PaperClipOutlined />} aria-label="Attach reference file" />
                      </Upload>
                    }
                  />
                  <div ref={chatEndRef} />
                  <Text type="secondary" style={{ fontSize: 12.5 }}>
                    Try: “What templates do you have?”, “Recreate the previous video as neon”, “Regenerate it with a new seed”.
                  </Text>
                </Col>
              </Row>
            </Card>
          </Col>
        </Row>),
              },
              {
                key: "setup", icon: <SettingOutlined />, label: "Setup",
                children: (<Row gutter={[16, 16]} align="top">
<Col span={24}><div className="setup-wrap">
<Card
              id="credentials-panel"
              className="section-card anchor-section"
              title="Credentials"
              extra={credStatus ? (
                <Space wrap>
                  <Tag color={credStatus.colab_url_set && credStatus.colab_token_set ? "green" : "default"}>
                    {credStatus.mode === "colab"
                      ? (credStatus.colab_url_set && credStatus.colab_token_set ? "GPU connected" : "GPU not connected")
                      : `mode: ${credStatus.mode}`}
                  </Tag>
                  <Tag color={credStatus.llm_model ? "blue" : "default"}>
                    {credStatus.llm_model ? `Oris: ${credStatus.llm_model}` : "Oris AI optional"}
                  </Tag>
                </Space>
              ) : <Tag>checking…</Tag>}
              
            >
              <Paragraph type="secondary" style={{ marginBottom: 10 }}>
                Saved only on this server (owner-only file; secrets are never sent back to the browser) and applied
                instantly — no restart. Anyone who can use this site could spend them, so set{" "}
                <Text code>WANGP_API_KEY</Text> on the server if you share the site.
              </Paragraph>
              <ol className="credential-steps">
                <li>Run the Colab notebook to the end — or locally: <Text code>python colab/colab_runner.py</Text> (add <Text code>--slow</Text> to follow along).</li>
                <li>Copy the URL + token from its READY box and paste them below (mode <Text code>colab</Text>).</li>
                <li><strong>Save</strong>, then <strong>Test Colab bridge</strong>.</li>
              </ol>
              <Button href="https://colab.research.google.com/github/iammeandmealone/wangp/blob/arena/22a1aac7-wangp/colab/WanGP_Colab.ipynb"
                target="_blank" style={{ marginBottom: 12 }}>
                Open the notebook in Colab ↗
              </Button>
              <Form layout="vertical">
                <Form.Item label="Pipeline mode" tooltip="cli/api = downloaded WanGP on a GPU machine · colab = your Colab GPU via the bridge below (default)">
                  <Select value={credMode} onChange={setCredMode} options={[
                    { value: "cli", label: "cli — downloaded WanGP on this machine (needs GPU)" },
                    { value: "api", label: "api — WanGP in-process (needs GPU)" },
                    { value: "colab", label: "colab — WanGP on your Colab GPU (needs URL + token below)" },
                  ]} />
                </Form.Item>
                <Form.Item label="Colab bridge URL" tooltip="The public tunnel URL printed by colab/WanGP_Colab.ipynb, e.g. https://your-session.trycloudflare.com">
                  <Input value={credColabUrl} onChange={(e) => setCredColabUrl(e.target.value)}
                    placeholder="https://your-session.trycloudflare.com" />
                </Form.Item>
                <Form.Item label="Colab bridge token" tooltip="The TOKEN value from your notebook (bridges started before the verify cell use it too)">
                  <Input.Password value={credColabToken} onChange={(e) => setCredColabToken(e.target.value)}
                    placeholder={credStatus?.colab_token_set ? "•••••••• saved — leave blank to keep" : "paste the TOKEN from your notebook"} />
                </Form.Item>
                {credStatus?.colab_token_set && (
                  <Checkbox checked={clearColabToken} onChange={(e) => setClearColabToken(e.target.checked)} style={{ marginBottom: 12 }}>
                    Remove the saved Colab token on save
                  </Checkbox>)}
                <Form.Item label="Oris LLM API key (optional)" tooltip="Set it and Oris uses the good primary model below (default gpt-4o, fallback gpt-4o-mini) via the base URL; leave unset for the built-in local planner">
                  <Input.Password value={credLlmKey} onChange={(e) => setCredLlmKey(e.target.value)}
                    placeholder={credStatus?.llm_key_set ? "•••••••• saved — leave blank to keep" : "sk-… (optional)"} />
                </Form.Item>
                {credStatus?.llm_key_set && (
                  <Checkbox checked={clearLlmKey} onChange={(e) => setClearLlmKey(e.target.checked)} style={{ marginBottom: 12 }}>
                    Remove the saved LLM key on save
                  </Checkbox>)}
                <Row gutter={12}>
                  <Col xs={24} lg={12}>
                    <Form.Item label="LLM base URL (OpenAI-compatible)">
                      <Input value={credLlmBase} onChange={(e) => setCredLlmBase(e.target.value)} placeholder="https://api.openai.com/v1" />
                    </Form.Item>
                  </Col>
                  <Col xs={24} md={12} lg={6}>
                    <Form.Item label="LLM model (primary)" tooltip="The good model tried first (default gpt-4o).">
                      <Input value={credLlmModel} onChange={(e) => setCredLlmModel(e.target.value)} placeholder="gpt-4o" />
                    </Form.Item>
                  </Col>
                  <Col xs={24} md={12} lg={6}>
                    <Form.Item label="LLM fallback model" tooltip="Tried automatically if the primary fails (default gpt-4o-mini); clear both models + key for the local planner.">
                      <Input value={credLlmFallback} onChange={(e) => setCredLlmFallback(e.target.value)} placeholder="gpt-4o-mini" />
                    </Form.Item>
                  </Col>
                </Row>
                <div style={{ marginBottom: 12 }}>
                  <Space wrap>
                    <Button onClick={() => {
                      setCredLlmBase("http://127.0.0.1:11434/v1");
                      setCredLlmModel("llama3.1");
                      setCredLlmFallback("");
                      message.success("Ollama preset filled — run `ollama pull llama3.1` on the backend machine, then Save credentials");
                    }}>Use Ollama preset (local, no key)</Button>
                    <Text type="secondary">Ollama speaks the same OpenAI-compatible API — no OpenAI key needed. Using the Colab notebook? Paste its Ollama tunnel <code>/v1</code> URL instead of localhost.</Text>
                  </Space>
                </div>
              </Form>
              <Space wrap>
                <Button type="primary" icon={<SendOutlined />} loading={credSaving} onClick={saveCredentials}>
                  Save credentials
                </Button>
                <Button icon={<SyncOutlined />} loading={credTesting} onClick={testColab} disabled={!credStatus?.colab_url_set}>
                  Test Colab bridge
                </Button>
                <Button icon={<CopyOutlined />} onClick={copyColabUrl} disabled={!credStatus?.colab_url_set}>
                  Copy URL
                </Button>
                <Button icon={<PlayCircleOutlined />} loading={testJobBusy} onClick={sendTestJob}
                  disabled={!(credStatus?.colab_url_set && credStatus?.mode === "colab")}>
                  Send tiny test job via Colab
                </Button>
              </Space>
              {!credStatus?.colab_url_set && (
                <Text type="secondary" style={{ display: "block", marginTop: 8 }}>
                  Paste the bridge URL above and click <strong>Save credentials</strong> — Test and Copy unlock once it’s saved.
                </Text>
              )}
              {credStatus?.colab_url_set && credStatus?.mode !== "colab" && (
                <Text type="secondary" style={{ display: "block", marginTop: 8 }}>
                  Bridge URL saved. Set <strong>Pipeline mode</strong> to <Text code>colab</Text> and Save — a passing bridge test switches it for you.
                </Text>
              )}
              {credStatus?.colab_url_set && credStatus?.mode === "colab" && (
                <Text type="secondary" style={{ display: "block", marginTop: 8 }}>
                  Tip: <strong>Send tiny test job via Colab</strong> proves the full pipeline (settings → files → GPU → output) end-to-end.
                </Text>
              )}
              {credTest && (
                <Alert
                  type={credTest.ok && credTest.wan_found ? "success" : credTest.ok ? "warning" : "error"}
                  showIcon
                  style={{ marginTop: 12 }}
                  message={credTest.ok
                    ? (credTest.wan_found ? "Colab bridge reachable and WanGP found on the runtime — ready to generate." : "Bridge reachable, but WanGP was NOT found on the Colab runtime — finish the notebook clone/install cell, then re-test.")
                    : "Colab bridge test failed."}
                  description={credTest.error || `gpu=${credTest.gpu || "unknown"}${credTest.cuda ? " (CUDA)" : ""} · wan_root=${credTest.wan_root || "—"} · auth_required=${credTest.auth_required} · jobs=${credTest.jobs ?? "—"}`}
                />
              )}
              <Text type="secondary" style={{ display: "block", marginTop: 10 }}>
                Current: mode <Text code>{credStatus?.mode || "…"}</Text> · Oris planner{" "}
                {(credStatus?.llm_model || credStatus?.llm_key_set)
                  ? <>uses LLM <Text code>{credStatus.llm_model || "gpt-4o"}</Text>
                      {credStatus.llm_fallback_model && <> → fallback <Text code>{credStatus.llm_fallback_model}</Text></>}
                      {" "}(transient errors retried, then local planner)</>
                  : "uses the local planner (no LLM model saved)"}.
              </Text>
            </Card>
            </div></Col>
        </Row>),
              },
            ]}
          />
        </div></Content>

      <Footer className="app-footer">
        Antwan studio · Queue → WanGP (<code>wgp.py --process</code> / in-process / Colab bridge) ·
        Mode <code>WANGP_MODE=cli|api|colab</code> — AI only · Docs in README.md
      </Footer>

      <Drawer
        open={!!detailJob}
        onClose={() => setJobDetail(null)}
        title={detailJob ? `${MODE_OPTIONS.find((o) => o.value === detailJob.mode)?.label || detailJob.mode} — job details` : "Job details"}
        width="min(520px, 100vw)"
        destroyOnClose
      >
        {detailJob && (<>
          <Descriptions size="small" column={1} bordered items={[
            { key: "id", label: "Job ID", children: (<Space wrap><Text code>{detailJob.id}</Text><Button size="small" icon={<CopyOutlined />} onClick={() => copyJobId(detailJob.id)}>Copy ID</Button></Space>) },
            { key: "status", label: "Status", children: (<Tag color={STATUS_COLORS[detailJob.status]}>{detailJob.status}{["running", "queued"].includes(detailJob.status) ? ` · ${detailJob.progress}%` : ""}</Tag>) },
            { key: "stage", label: "Stage", children: detailJob.stage || "—" },
            { key: "created", label: "Created", children: new Date(detailJob.created_at).toLocaleString() },
            { key: "model", label: "Model", children: detailJob.model_type || "default model" },
            { key: "spec", label: "Spec", children: `${detailJob.resolution || "—"} · ${detailJob.video_length ?? "—"} frames · ${detailJob.num_inference_steps ?? "—"} steps · seed ${detailJob.seed ?? "—"}` },
            ...(detailJob.series_id ? [{ key: "series", label: "Series", children: `Shot ${(detailJob.shot_index ?? 0) + 1}` }] : []),
            { key: "prompt", label: "Prompt", children: <span style={{ whiteSpace: "pre-wrap" }}>{detailJob.prompt || "(no prompt)"}</span> },
            ...(detailJob.negative_prompt ? [{ key: "neg", label: "Negative prompt", children: <span style={{ whiteSpace: "pre-wrap" }}>{detailJob.negative_prompt}</span> }] : []),
            ...(detailJob.error ? [{ key: "error", label: "Error", children: <Text type="danger">{detailJob.error}</Text> }] : []),
          ]} />

          <Paragraph strong style={{ marginTop: 18, marginBottom: 8 }}>Inputs</Paragraph>
          {(detailJob.input_names || []).length ? (detailJob.input_names || []).map((name) => {
            const u = `/api/jobs/${detailJob.id}/files/${encodeURIComponent(name)}`;
            return (<div key={name} style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center", marginBottom: 6 }}>
              <Text ellipsis title={name}>{name}</Text>
              <Space>
                <Button size="small" href={u} target="_blank">Open</Button>
                <Button size="small" icon={<DownloadOutlined />} href={u} download>Download</Button>
              </Space>
            </div>);
          }) : <Text type="secondary">No input files recorded.</Text>}

          <Paragraph strong style={{ marginTop: 18, marginBottom: 8 }}>Outputs</Paragraph>
          {(detailJob.output_names || []).length ? (detailJob.output_names || []).map((name) => {
            const u = `/api/jobs/${detailJob.id}/files/${encodeURIComponent(name)}`;
            return (<div key={name} style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center", marginBottom: 6 }}>
              <Text ellipsis title={name}>{name}</Text>
              <Space>
                <Button size="small" href={u} target="_blank">Open</Button>
                <Button size="small" icon={<DownloadOutlined />} href={u} download>Download</Button>
                <Button size="small" loading={usingGalleryItem}
                  onClick={() => { const j = detailJob; setJobDetail(null); useGalleryItemInCreate(j, name); }}>
                  {/\.(mp4|webm|mov)$/i.test(name) ? "Use as guide" : "Use in Create"}
                </Button>
              </Space>
            </div>);
          }) : <Text type="secondary">No outputs yet.</Text>}

          <Paragraph strong style={{ marginTop: 18, marginBottom: 8 }}>Settings JSON</Paragraph>
          <pre className="tool-detail" style={{ maxHeight: 260, overflow: "auto" }}>{JSON.stringify(detailJob.settings || {}, null, 2)}</pre>

          <Space wrap style={{ marginTop: 14 }}>
            <Button onClick={() => { const j = detailJob; setJobDetail(null); reuseJob(j); }}>Reuse settings</Button>
            <Button icon={<CopyOutlined />} onClick={() => copyJobSettings(detailJob)}>Copy settings JSON</Button>
            <Button icon={<DownloadOutlined />} onClick={() => downloadJobSettings(detailJob)}>Download settings JSON</Button>
            {(detailJob.output_names || []).length > 0 && (
              <Button onClick={() => { const j = detailJob; setJobDetail(null); openInGallery(j, j.output_names[0]); }}>View in Gallery</Button>
            )}
          </Space>
        </>)}
      </Drawer>

      <Modal open={paletteOpen} onCancel={() => { setPaletteOpen(false); setPaletteQuery(""); }}
        title="Command palette" footer={null} destroyOnClose width={520}>
        <Input autoFocus placeholder="Type a command — e.g. gallery, attach, test bridge…"
          value={paletteQuery} onChange={(e) => { setPaletteQuery(e.target.value); setPaletteIndex(0); }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); setPaletteIndex((i) => Math.min(i + 1, Math.max(0, paletteShown.length - 1))); }
            else if (e.key === "ArrowUp") { e.preventDefault(); setPaletteIndex((i) => Math.max(0, i - 1)); }
            else if (e.key === "Enter" && paletteShown[paletteActive]) runPalette(paletteShown[paletteActive]);
          }} />
        <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 2, maxHeight: 360, overflowY: "auto" }}>
          {paletteShown.map((c, i) => (
            <Button key={c.label} type="text"
              style={{ display: "flex", justifyContent: "space-between", alignItems: "center", textAlign: "left",
                       background: i === paletteActive ? "#f0f0ea" : undefined }}
              onMouseEnter={() => setPaletteIndex(i)}
              onClick={() => runPalette(c)}>
              <span>{c.label}</span><Text type="secondary">{c.hint}</Text>
            </Button>
          ))}
          {paletteShown.length === 0 && <Text type="secondary" style={{ padding: 8 }}>No matching commands.</Text>}
        </div>
        <Text type="secondary" style={{ display: "block", marginTop: 8, fontSize: 12.5 }}>↑↓ navigate · Enter run · Esc close</Text>
      </Modal>

      <Modal open={shortcutsOpen} onCancel={() => setShortcutsOpen(false)}
        title="Shortcuts & gestures" footer={null} destroyOnClose>
        <Descriptions size="small" column={1} items={[
          { key: "submit", label: "Submit in Create", children: (<Space><Tag>Ctrl</Tag>+<Tag>Enter</Tag><Text type="secondary">or Cmd + Enter</Text></Space>) },
          { key: "palette", label: "Command palette", children: (<Space><Tag>Ctrl</Tag>+<Tag>K</Tag><Text type="secondary">or Cmd + K — jump anywhere, run actions</Text></Space>) },
          { key: "tabs", label: "Switch tabs", children: (<Space wrap><Tag>1</Tag><span>Create</span><Tag>2</Tag><span>Jobs</span><Tag>3</Tag><span>Gallery</span><Tag>4</Tag><span>Oris</span><Tag>5</Tag><span>Setup</span></Space>) },
          { key: "paste", label: "Attach files", children: "Paste copied files/images, or drop files anywhere on Create (media slots) or Oris (chat attachments)." },
          { key: "help", label: "This help", children: (<Space><Tag>?</Tag><Text type="secondary">outside a text field</Text></Space>) },
          { key: "esc", label: "Close dialogs", children: <Tag>Esc</Tag> },
        ]} />
        <Text type="secondary" style={{ display: "block", marginTop: 10, fontSize: 12.5 }}>
          Number keys do nothing while you are typing, and the help dialog can also be opened with the ? button in the header.
        </Text>
      </Modal>

      {/* Mobile-app bottom tab bar (<=900px only, see index.css) */}
      {(dragOver && (page === "create" || page === "agent")) && (
        <div className="drop-overlay">
          <div className="drop-overlay-box">Drop media to attach<br /><Text type="secondary">{page === "create" ? "image / video → matching slot" : "files → chat attachments"}</Text></div>
        </div>
      )}
      <div className="mobile-tab-spacer" />
      <nav className="mobile-tabbar" aria-label="App sections">
        {mobileTabs.map((tab) => (
          <button
            key={tab.key}
            type="button"
            className={page === tab.key ? "active" : ""}
            aria-current={page === tab.key ? "true" : undefined}
            onClick={() => goToPanel(tab)}
          >
            {tab.icon}
            <span>{tab.label}</span>
          </button>
        ))}
      </nav>
    </Layout>
  );
}
