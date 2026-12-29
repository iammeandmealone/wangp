import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MessageInstance } from "antd/es/message/interface";
import {
  api, authHeaders, ensureNotifyPermission, getApiKey, getInstanceId,
  normalizeJobs, pushBrowserNotification,
  setApiKey as persistApiKey, setInstanceId as persistInstanceId,
} from "../api";
import type { Credentials, Health, Job, ModelInfo, OrisMessage, OrisSession, OrisTemplate, Preset } from "../types";

export interface BridgeResult {
  ok: boolean;
  detail?: string;
  [key: string]: unknown;
}

export interface WangpResult {
  ok?: boolean;
  errors?: string[];
  [key: string]: unknown;
}

type ListLike<T> = T[] | { [k: string]: unknown } | undefined | null;

/** Accept either a bare array or an object wrapping it under `key`. */
function listOf<T>(data: ListLike<T>, key: string): T[] {
  if (Array.isArray(data)) return data as T[];
  const wrapped = data && typeof data === "object" ? (data as Record<string, unknown>)[key] : undefined;
  return Array.isArray(wrapped) ? (wrapped as T[]) : [];
}

const errMsg = (err: unknown, fallback = ""): string =>
  err instanceof Error ? err.message : fallback;

/**
 * Centralized app core for Antwan Studio.
 * Owns backend state, polling, job actions, credentials, and Oris streaming chat.
 */
export function useAntwanCore(message: MessageInstance) {
  const [health, setHealth] = useState<Health | null>(null);
  const [credStatus, setCredStatus] = useState<Credentials | null>(null);
  const [instanceId, setInstanceIdState] = useState<string>(() => getInstanceId());
  const [apiKey, setApiKeyState] = useState<string>(() => getApiKey());
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [templates, setTemplates] = useState<OrisTemplate[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [liveJobs, setLiveJobs] = useState(false);
  const knownStatusRef = useRef<Record<string, string>>({});

  const [submitting, setSubmitting] = useState(false);
  const [validating, setValidating] = useState(false);
  const [formError, setFormError] = useState("");
  const [wangpResult, setWangpResult] = useState<WangpResult | null>(null);

  const [credSaving, setCredSaving] = useState(false);
  const [bridgeTesting, setBridgeTesting] = useState(false);
  const [bridgeResult, setBridgeResult] = useState<BridgeResult | null>(null);

  const [sessions, setSessions] = useState<OrisSession[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<OrisMessage[]>([]);
  const [agentSending, setAgentSending] = useState(false);
  const [agentError, setAgentError] = useState("");
  const streamAbortRef = useRef<AbortController | null>(null);

  const loadHealth = useCallback(async () => {
    try { setHealth(await api.health()); } catch { /* ignore */ }
  }, []);

  const loadCredentials = useCallback(async () => {
    try { setCredStatus(await api.credentials()); } catch { /* ignore */ }
  }, []);

  const loadJobs = useCallback(async () => {
    try {
      const data = await api.jobs(200);
      setJobs(Array.isArray(data) ? data : []);
    } catch { /* ignore */ }
  }, []);

  const loadModels = useCallback(async () => {
    try {
      const data = await api.models();
      setModels(listOf<ModelInfo>(data as ListLike<ModelInfo>, "models"));
    } catch { /* ignore */ }
  }, []);

  const loadPresets = useCallback(async () => {
    try {
      const data = await api.presets();
      setPresets(listOf<Preset>(data as ListLike<Preset>, "presets"));
    } catch { /* ignore */ }
  }, []);

  const loadTemplates = useCallback(async () => {
    try {
      const data = await api.templates();
      setTemplates(listOf<OrisTemplate>(data as ListLike<OrisTemplate>, "templates"));
    } catch { /* ignore */ }
  }, []);

  const loadSessions = useCallback(async () => {
    try {
      const data = await api.sessions();
      const list: OrisSession[] = Array.isArray(data) ? data : [];
      setSessions(list);
      if (!sessionId && list.length > 0) setSessionId(list[0].id);
    } catch { /* ignore */ }
  }, [sessionId]);

  useEffect(() => {
    loadHealth();
    loadCredentials();
    loadModels();
    loadPresets();
    loadTemplates();
    loadJobs();
    loadSessions();
  }, [loadHealth, loadCredentials, loadModels, loadPresets, loadTemplates, loadJobs, loadSessions]);

  useEffect(() => {
    const id = setInterval(() => {
      loadHealth();
      loadCredentials();
      loadJobs();
    }, 5000);
    return () => clearInterval(id);
  }, [loadCredentials, loadHealth, loadJobs]);

  // Live job feed (SSE). Keeps progress/stage moving and lets us alert the
  // moment a video finishes; the 5 s poller above is the fallback.
  useEffect(() => {
    const ctrl = new AbortController();
    let alive = true;
    (async () => {
      try {
        const res = await fetch("/api/jobs/stream", {
          headers: authHeaders(),
          signal: ctrl.signal,
        });
        if (!res.ok || !res.body) return;
        setLiveJobs(true);
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = "";
        while (alive) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const parts = buf.split("\n\n");
          buf = parts.pop() || "";
          for (const part of parts) {
            const line = part.split("\n").find((l) => l.startsWith("data:"));
            if (!line) continue;
            try {
              const list: unknown = JSON.parse(line.slice(5).trim());
              if (Array.isArray(list)) setJobs(normalizeJobs(list));
            } catch { /* ignore a malformed chunk */ }
          }
        }
      } catch {
        // Stream blocked/unsupported — polling keeps the studio correct.
      } finally {
        if (alive) setLiveJobs(false);
      }
    })();
    return () => { alive = false; ctrl.abort(); };
  }, [instanceId, apiKey]);

  // Alert on transitions we missed while away (queued/running -> terminal).
  useEffect(() => {
    const prev = knownStatusRef.current;
    for (const j of jobs) {
      const before = prev[j.id];
      if (before && before !== j.status) {
        const label = (j.prompt || j.mode || "Video").slice(0, 60);
        if (j.status === "completed") {
          message.success(`Video ready · ${label}`);
          pushBrowserNotification("Antwan · video ready", label);
        } else if (j.status === "failed") {
          message.error(`Job ${String(j.id).slice(0, 8)} failed`);
        }
      }
      prev[j.id] = j.status;
    }
  }, [jobs, message]);

  useEffect(() => {
    if (!sessionId) { setMessages([]); return; }
    api.session(sessionId)
      .then((data) => setMessages(data?.messages || []))
      .catch(() => setMessages([]));
  }, [sessionId]);

  const submitJob = useCallback(async (formData: FormData): Promise<boolean> => {
    setFormError("");
    setSubmitting(true);
    try {
      await api.createJob(formData);
      ensureNotifyPermission();   // ask now, while the click is a user gesture
      message.success("Video queued");
      await loadJobs();
      return true;
    } catch (err) {
      setFormError(errMsg(err, "Failed to create job"));
      return false;
    } finally {
      setSubmitting(false);
    }
  }, [loadJobs, message]);

  const validateJob = useCallback(async (formData: FormData) => {
    setFormError("");
    setWangpResult(null);
    setValidating(true);
    try {
      setWangpResult(await api.validateWangp(formData) as WangpResult);
    } catch (err) {
      setFormError(errMsg(err, "Validation failed"));
    } finally {
      setValidating(false);
    }
  }, []);

  const cancelJob = useCallback(async (id: string) => {
    try { await api.cancelJob(id); message.info("Cancelled"); loadJobs(); }
    catch (err) { message.error(errMsg(err)); }
  }, [loadJobs, message]);

  const retryJob = useCallback(async (id: string) => {
    try { await api.retryJob(id); message.success("Queued retry"); loadJobs(); }
    catch (err) { message.error(errMsg(err)); }
  }, [loadJobs, message]);

  const deleteJob = useCallback(async (id: string) => {
    try { await api.deleteJob(id); message.success("Deleted"); loadJobs(); }
    catch (err) { message.error(errMsg(err)); }
  }, [loadJobs, message]);

  const saveCredentials = useCallback(async (payload: Record<string, unknown>) => {
    setCredSaving(true);
    try {
      await api.saveCredentials(payload);
      message.success("Saved and applied");
      loadHealth();
      loadCredentials();
    } catch (err) {
      message.error(errMsg(err, "Failed to save"));
    } finally {
      setCredSaving(false);
    }
  }, [loadCredentials, loadHealth, message]);

  const testBridge = useCallback(async () => {
    setBridgeTesting(true);
    setBridgeResult(null);
    try {
      setBridgeResult(await api.testColabBridge() as BridgeResult);
    } catch (err) {
      setBridgeResult({ ok: false, detail: errMsg(err) });
    } finally {
      setBridgeTesting(false);
    }
  }, []);

  const newSession = useCallback(async () => {
    try {
      const s = await api.createSession("New chat");
      await loadSessions();
      if (s?.id) setSessionId(s.id);
    } catch (err) {
      setAgentError(errMsg(err));
    }
  }, [loadSessions]);

  const deleteSession = useCallback(async () => {
    if (!sessionId) return;
    try {
      await api.deleteSession(sessionId);
      setSessionId(null);
      setMessages([]);
      loadSessions();
    } catch (err) {
      setAgentError(errMsg(err));
    }
  }, [loadSessions, sessionId]);

  const sendToOris = useCallback(async (text: string, profile: string, files: File[] = []) => {
    setAgentError("");
    let sid = sessionId;
    if (!sid) {
      try {
        const s = await api.createSession(text.slice(0, 40));
        sid = s.id;
        setSessionId(sid);
        loadSessions();
      } catch (err) {
        setAgentError(errMsg(err));
        return;
      }
    }

    const userMsg: OrisMessage = { id: `u-${Date.now()}`, role: "user", content: text };
    const assistantId = `a-${Date.now()}`;
    setMessages((prev) => [...prev, userMsg, { id: assistantId, role: "assistant", content: "" }]);
    setAgentSending(true);

    const ctrl = new AbortController();
    streamAbortRef.current = ctrl;

    const setAssistant = (content: string) =>
      setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, content } : m)));

    try {
      const fd = new FormData();
      fd.append("message", text);
      fd.append("context", JSON.stringify({ profile: profile || "general" }));
      for (const f of files || []) {
        fd.append("files", f);
      }

      const res = await fetch(`/api/oris/sessions/${encodeURIComponent(sid)}/messages/stream`, {
        method: "POST",
        headers: authHeaders(),
        body: fd,
        signal: ctrl.signal,
      });
      if (!res.ok) throw new Error(await res.text());
      if (!res.body) throw new Error("Empty response from the chat stream");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop() || "";
        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          const raw = line.slice(5).trim();
          if (!raw) continue;
          try {
            const evt = JSON.parse(raw) as {
              type?: string; text?: string; message?: string; step?: { tool?: string };
            };
            if (evt.type === "thought" && evt.text) {
              setAssistant(`Thinking: ${evt.text}`);
            } else if (evt.type === "tool" && evt.step?.tool) {
              const label = String(evt.step.tool).replace(/_/g, " ");
              setAssistant(`Running ${label}…`);
            } else if (evt.type === "final" && evt.text) {
              setAssistant(evt.text);
            } else if (evt.type === "error" && evt.message) {
              setAgentError(evt.message);
            }
          } catch { /* ignore malformed chunk */ }
        }
      }
      loadJobs();
    } catch (err) {
      if (!(err instanceof Error && err.name === "AbortError")) setAgentError(errMsg(err, "Chat error"));
    } finally {
      setAgentSending(false);
      streamAbortRef.current = null;
    }
  }, [loadJobs, loadSessions, sessionId]);

  const stopOris = useCallback(() => {
    streamAbortRef.current?.abort();
  }, []);

  const updateApiKey = useCallback((nextKey: string | null | undefined) => {
    const clean = (nextKey || "").trim();
    persistApiKey(clean);
    setApiKeyState(clean);
    message.success(clean ? "Access key saved in browser" : "Access key cleared");
    loadHealth();
    loadCredentials();
    loadJobs();
  }, [loadCredentials, loadHealth, loadJobs, message]);

  const switchInstance = useCallback((nextId: string) => {
    const clean = persistInstanceId(nextId);
    setInstanceIdState(clean);
    setApiKeyState(getApiKey());
    setSessionId(null);
    setMessages([]);
    knownStatusRef.current = {};
    message.success(`Switched to instance "${clean}"`);
    loadHealth();
    loadCredentials();
    loadJobs();
    loadSessions();
  }, [loadCredentials, loadHealth, loadJobs, loadSessions, message]);

  const derived = useMemo(() => ({
    runningCount: jobs.filter((j) => j.status === "running").length,
    queuedCount: jobs.filter((j) => j.status === "queued").length,
    gpuConnected: Boolean(credStatus?.colab_url_set && credStatus?.colab_token_set),
    authRequired: Boolean(health?.auth_required),
  }), [credStatus, health, jobs]);

  return {
    health, credStatus, models, presets, templates, jobs, liveJobs, loadJobs,
    instanceId, switchInstance,
    apiKey, updateApiKey,
    submitting, validating, formError, wangpResult, submitJob, validateJob,
    cancelJob, retryJob, deleteJob,
    credSaving, bridgeTesting, bridgeResult, saveCredentials, testBridge,
    sessions, sessionId, setSessionId, messages, agentSending, agentError,
    newSession, deleteSession, sendToOris, stopOris,
    ...derived,
  };
}

export type AntwanCore = ReturnType<typeof useAntwanCore>;
