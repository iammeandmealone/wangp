import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api, authHeaders, ensureNotifyPermission, getApiKey, getInstanceId,
  normalizeJobs, pushBrowserNotification,
  setApiKey as persistApiKey, setInstanceId as persistInstanceId,
} from "../api";

/**
 * Centralized app core for Antwan Studio.
 * Owns backend state, polling, job actions, credentials, and Oris streaming chat.
 */
export function useAntwanCore(message) {
  const [health, setHealth] = useState(null);
  const [credStatus, setCredStatus] = useState(null);
  const [instanceId, setInstanceIdState] = useState(() => getInstanceId());
  const [apiKey, setApiKeyState] = useState(() => getApiKey());
  const [models, setModels] = useState([]);
  const [presets, setPresets] = useState([]);
  const [templates, setTemplates] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [liveJobs, setLiveJobs] = useState(false);
  const knownStatusRef = useRef({});

  const [submitting, setSubmitting] = useState(false);
  const [validating, setValidating] = useState(false);
  const [formError, setFormError] = useState("");
  const [wangpResult, setWangpResult] = useState(null);

  const [credSaving, setCredSaving] = useState(false);
  const [bridgeTesting, setBridgeTesting] = useState(false);
  const [bridgeResult, setBridgeResult] = useState(null);

  const [sessions, setSessions] = useState([]);
  const [sessionId, setSessionId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [agentSending, setAgentSending] = useState(false);
  const [agentError, setAgentError] = useState("");
  const streamAbortRef = useRef(null);

  const loadHealth = useCallback(async () => {
    try { setHealth(await api.health()); } catch { /* ignore */ }
  }, []);

  const loadCredentials = useCallback(async () => {
    try { setCredStatus(await api.credentials()); } catch { /* ignore */ }
  }, []);

  const loadJobs = useCallback(async () => {
    try {
      const data = await api.jobs(200);
      setJobs(Array.isArray(data) ? data : data?.jobs || []);
    } catch { /* ignore */ }
  }, []);

  const loadModels = useCallback(async () => {
    try {
      const data = await api.models();
      setModels(Array.isArray(data) ? data : data?.models || []);
    } catch { /* ignore */ }
  }, []);

  const loadPresets = useCallback(async () => {
    try {
      const data = await api.presets();
      setPresets(Array.isArray(data) ? data : data?.presets || []);
    } catch { /* ignore */ }
  }, []);

  const loadTemplates = useCallback(async () => {
    try {
      const data = await api.templates();
      setTemplates(Array.isArray(data) ? data : data?.templates || []);
    } catch { /* ignore */ }
  }, []);

  const loadSessions = useCallback(async () => {
    try {
      const data = await api.sessions();
      const list = Array.isArray(data) ? data : data?.sessions || [];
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
              const list = JSON.parse(line.slice(5).trim());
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

  const submitJob = useCallback(async (formData) => {
    setFormError("");
    setSubmitting(true);
    try {
      await api.createJob(formData);
      ensureNotifyPermission();   // ask now, while the click is a user gesture
      message.success("Video queued");
      await loadJobs();
      return true;
    } catch (err) {
      setFormError(err.message || "Failed to create job");
      return false;
    } finally {
      setSubmitting(false);
    }
  }, [loadJobs, message]);

  const validateJob = useCallback(async (formData) => {
    setFormError("");
    setWangpResult(null);
    setValidating(true);
    try {
      setWangpResult(await api.validateWangp(formData));
    } catch (err) {
      setFormError(err.message || "Validation failed");
    } finally {
      setValidating(false);
    }
  }, []);

  const cancelJob = useCallback(async (id) => {
    try { await api.cancelJob(id); message.info("Cancelled"); loadJobs(); }
    catch (err) { message.error(err.message); }
  }, [loadJobs, message]);

  const retryJob = useCallback(async (id) => {
    try { await api.retryJob(id); message.success("Queued retry"); loadJobs(); }
    catch (err) { message.error(err.message); }
  }, [loadJobs, message]);

  const deleteJob = useCallback(async (id) => {
    try { await api.deleteJob(id); message.success("Deleted"); loadJobs(); }
    catch (err) { message.error(err.message); }
  }, [loadJobs, message]);

  const saveCredentials = useCallback(async (payload) => {
    setCredSaving(true);
    try {
      await api.saveCredentials(payload);
      message.success("Saved and applied");
      loadHealth();
      loadCredentials();
    } catch (err) {
      message.error(err.message || "Failed to save");
    } finally {
      setCredSaving(false);
    }
  }, [loadCredentials, loadHealth, message]);

  const testBridge = useCallback(async () => {
    setBridgeTesting(true);
    setBridgeResult(null);
    try {
      setBridgeResult(await api.testColabBridge());
    } catch (err) {
      setBridgeResult({ ok: false, detail: err.message });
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
      setAgentError(err.message);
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
      setAgentError(err.message);
    }
  }, [loadSessions, sessionId]);

  const sendToOris = useCallback(async (text, profile, files = []) => {
    setAgentError("");
    let sid = sessionId;
    if (!sid) {
      try {
        const s = await api.createSession(text.slice(0, 40));
        sid = s.id;
        setSessionId(sid);
        loadSessions();
      } catch (err) {
        setAgentError(err.message);
        return;
      }
    }

    const userMsg = { id: `u-${Date.now()}`, role: "user", content: text };
    const assistantId = `a-${Date.now()}`;
    setMessages((prev) => [...prev, userMsg, { id: assistantId, role: "assistant", content: "" }]);
    setAgentSending(true);

    const ctrl = new AbortController();
    streamAbortRef.current = ctrl;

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
            const evt = JSON.parse(raw);
            if (evt.type === "thought" && evt.text) {
              setMessages((prev) =>
                prev.map((m) => (m.id === assistantId ? { ...m, content: `Thinking: ${evt.text}` } : m))
              );
            } else if (evt.type === "tool" && evt.step?.tool) {
              const label = String(evt.step.tool).replace(/_/g, " ");
              setMessages((prev) =>
                prev.map((m) => (m.id === assistantId ? { ...m, content: `Running ${label}…` } : m))
              );
            } else if (evt.type === "final" && evt.text) {
              setMessages((prev) =>
                prev.map((m) => (m.id === assistantId ? { ...m, content: evt.text } : m))
              );
            } else if (evt.type === "error" && evt.message) {
              setAgentError(evt.message);
            }
          } catch { /* ignore malformed chunk */ }
        }
      }
      loadJobs();
    } catch (err) {
      if (err.name !== "AbortError") setAgentError(err.message || "Chat error");
    } finally {
      setAgentSending(false);
      streamAbortRef.current = null;
    }
  }, [loadJobs, loadSessions, sessionId]);

  const stopOris = useCallback(() => {
    streamAbortRef.current?.abort();
  }, []);

  const updateApiKey = useCallback((nextKey) => {
    const clean = (nextKey || "").trim();
    persistApiKey(clean);
    setApiKeyState(clean);
    message.success(clean ? "Access key saved in browser" : "Access key cleared");
    loadHealth();
    loadCredentials();
    loadJobs();
  }, [loadCredentials, loadHealth, loadJobs, message]);

  const switchInstance = useCallback((nextId) => {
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
