import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MessageInstance } from "antd/es/message/interface";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api, authHeaders, ensureNotifyPermission, errorFromResponse, friendlyError, getApiKey, getInstanceId,
  normalizeJobs, pushBrowserNotification,
  setApiKey as persistApiKey, setInstanceId as persistInstanceId,
} from "../api";
import type { Credentials, Health, Job, ModelInfo, OrisMessage, OrisSession, OrisTemplate, Preset } from "../types";

export interface BridgeResult {
  ok: boolean;
  detail?: string;
  [key: string]: unknown;
}

export interface LlmResult {
  ok: boolean;
  detail?: string;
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

const errMsg = (err: unknown, fallback = "Something went wrong."): string =>
  friendlyError(err, fallback);

const NO_JOBS: Job[] = [];
const NO_MESSAGES: OrisMessage[] = [];
const NO_SESSIONS: OrisSession[] = [];

/**
 * Centralized app core for Antwan Studio.
 *
 * Server state lives in TanStack Query: health, credentials, jobs, models,
 * presets, templates, sessions and the open chat. Polling is per query; the
 * jobs SSE feed writes straight into the jobs cache. Everything is keyed by
 * instance and access key, so switching either starts from a clean slate.
 * Oris streaming chat is a manual fetch that writes into the session cache.
 */
export function useAntwanCore(message: MessageInstance) {
  const qc = useQueryClient();
  const [instanceId, setInstanceIdState] = useState<string>(() => getInstanceId());
  const [apiKey, setApiKeyState] = useState<string>(() => getApiKey());
  const scope = [instanceId, apiKey] as const;
  const knownStatusRef = useRef<Record<string, string>>({});
  const streamAbortRef = useRef<AbortController | null>(null);

  const [sessionId, setSessionId] = useState<string | null>(null);
  const [liveJobs, setLiveJobs] = useState(false);
  const [formError, setFormError] = useState("");
  const [wangpResult, setWangpResult] = useState<WangpResult | null>(null);
  const [bridgeResult, setBridgeResult] = useState<BridgeResult | null>(null);
  const [llmResult, setLlmResult] = useState<LlmResult | null>(null);
  const [agentError, setAgentError] = useState("");
  const [agentSending, setAgentSending] = useState(false);

  // ---- reads -------------------------------------------------------------
  const healthQ = useQuery({
    queryKey: ["health", ...scope],
    queryFn: () => api.health(),
    refetchInterval: 5000,
  });
  const credQ = useQuery({
    queryKey: ["credentials", ...scope],
    queryFn: () => api.credentials(),
    refetchInterval: 5000,
  });
  const jobsQ = useQuery({
    queryKey: ["jobs", ...scope],
    queryFn: () => api.jobs(200),
    refetchInterval: 5000,
  });
  const modelsQ = useQuery({
    queryKey: ["models", ...scope],
    queryFn: async () => listOf<ModelInfo>(await api.models() as ListLike<ModelInfo>, "models"),
    staleTime: Infinity,
  });
  const presetsQ = useQuery({
    queryKey: ["presets", ...scope],
    queryFn: async () => listOf<Preset>(await api.presets() as ListLike<Preset>, "presets"),
    staleTime: Infinity,
  });
  const templatesQ = useQuery({
    queryKey: ["templates", ...scope],
    queryFn: async () => listOf<OrisTemplate>(await api.templates() as ListLike<OrisTemplate>, "templates"),
    staleTime: Infinity,
  });
  const sessionsQ = useQuery({
    queryKey: ["sessions", ...scope],
    queryFn: async () => listOf<OrisSession>(await api.sessions() as ListLike<OrisSession>, "sessions"),
  });
  const sessionQ = useQuery({
    queryKey: ["session", sessionId, ...scope],
    queryFn: () => api.session(sessionId as string),
    enabled: Boolean(sessionId),
  });

  const health: Health | null = healthQ.data ?? null;
  const credStatus: Credentials | null = credQ.data ?? null;
  const jobs: Job[] = jobsQ.data ?? NO_JOBS;
  const models: ModelInfo[] = modelsQ.data ?? [];
  const presets: Preset[] = presetsQ.data ?? [];
  const templates: OrisTemplate[] = templatesQ.data ?? [];
  const sessions: OrisSession[] = sessionsQ.data ?? NO_SESSIONS;
  const messages: OrisMessage[] = (sessionId && sessionQ.data?.messages) || NO_MESSAGES;

  const invalidateJobs = useCallback(() => qc.invalidateQueries({ queryKey: ["jobs"] }), [qc]);
  const invalidateSessions = useCallback(() => qc.invalidateQueries({ queryKey: ["sessions"] }), [qc]);

  /** Patch the open chat's cached messages (used while a reply streams in). */
  const patchMessages = useCallback((sid: string, fn: (list: OrisMessage[]) => OrisMessage[]) => {
    qc.setQueryData<OrisSession>(["session", sid, ...scope], (old) => ({
      ...(old || { id: sid, title: "" }),
      messages: fn(old?.messages || []),
    }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qc, instanceId, apiKey]);

  // ---- live job feed (SSE) -------------------------------------------------
  // Keeps progress/stage moving and lets us alert the moment a video finishes;
  // the 5 s poll above is the fallback.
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
              if (Array.isArray(list)) {
                qc.setQueryData<Job[]>(["jobs", ...scope], normalizeJobs(list));
              }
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
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instanceId, apiKey, qc]);

  // Open the first chat once the list loads.
  useEffect(() => {
    if (!sessionId && sessions.length > 0) setSessionId(sessions[0].id);
  }, [sessionId, sessions]);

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

  // ---- mutations -----------------------------------------------------------
  const createJobM = useMutation({ mutationFn: (fd: FormData) => api.createJob(fd) });
  const validateM = useMutation({ mutationFn: (fd: FormData) => api.validateWangp(fd) });
  const bridgeM = useMutation({ mutationFn: () => api.testColabBridge() });
  const llmM = useMutation({ mutationFn: () => api.testLlm() });
  const saveCredM = useMutation({ mutationFn: (payload: Record<string, unknown>) => api.saveCredentials(payload) });
  const createSessionM = useMutation({ mutationFn: (title: string) => api.createSession(title) });
  const deleteSessionM = useMutation({ mutationFn: (id: string) => api.deleteSession(id) });
  const jobActionM = useMutation({
    mutationFn: ({ kind, id }: { kind: "cancel" | "retry" | "delete"; id: string }) => {
      if (kind === "cancel") return api.cancelJob(id);
      if (kind === "retry") return api.retryJob(id);
      return api.deleteJob(id);
    },
  });

  const submitJob = useCallback(async (formData: FormData): Promise<boolean> => {
    setFormError("");
    try {
      await createJobM.mutateAsync(formData);
      ensureNotifyPermission();   // ask now, while the click is a user gesture
      message.success("Video queued");
      await invalidateJobs();
      return true;
    } catch (err) {
      setFormError(errMsg(err, "Failed to create job"));
      return false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateJobs, message]);

  const validateJob = useCallback(async (formData: FormData) => {
    setFormError("");
    setWangpResult(null);
    try {
      setWangpResult(await validateM.mutateAsync(formData) as WangpResult);
    } catch (err) {
      setFormError(errMsg(err, "Validation failed"));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const runJobAction = useCallback(async (kind: "cancel" | "retry" | "delete", id: string, ok: string) => {
    try {
      await jobActionM.mutateAsync({ kind, id });
      message.success(ok);
      invalidateJobs();
    } catch (err) {
      message.error(errMsg(err));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateJobs, message]);

  const cancelJob = useCallback((id: string) => runJobAction("cancel", id, "Cancelled"), [runJobAction]);
  const retryJob = useCallback((id: string) => runJobAction("retry", id, "Queued retry"), [runJobAction]);
  const deleteJob = useCallback((id: string) => runJobAction("delete", id, "Deleted"), [runJobAction]);

  const saveCredentials = useCallback(async (payload: Record<string, unknown>) => {
    try {
      await saveCredM.mutateAsync(payload);
      message.success("Saved and applied");
      qc.invalidateQueries({ queryKey: ["health"] });
      qc.invalidateQueries({ queryKey: ["credentials"] });
    } catch (err) {
      message.error(errMsg(err, "Failed to save"));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qc, message]);

  const testBridge = useCallback(async () => {
    setBridgeResult(null);
    try {
      setBridgeResult(await bridgeM.mutateAsync() as BridgeResult);
    } catch (err) {
      setBridgeResult({ ok: false, detail: errMsg(err) });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const testLlm = useCallback(async () => {
    setLlmResult(null);
    try {
      const r = await llmM.mutateAsync() as Record<string, unknown>;
      const ok = r.ok === true;
      const model = String(r.model || "");
      const ms = typeof r.latency_ms === "number" ? ` in ${r.latency_ms} ms` : "";
      setLlmResult({ ok, detail: ok ? `${model} answered${ms}.` : String(r.error || "No response from the model.") });
    } catch (err) {
      setLlmResult({ ok: false, detail: errMsg(err) });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const newSession = useCallback(async () => {
    try {
      const s = await createSessionM.mutateAsync("New chat");
      await invalidateSessions();
      if (s?.id) setSessionId(s.id);
    } catch (err) {
      setAgentError(errMsg(err));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateSessions]);

  const deleteSession = useCallback(async () => {
    if (!sessionId) return;
    try {
      await deleteSessionM.mutateAsync(sessionId);
      setSessionId(null);
      qc.removeQueries({ queryKey: ["session", sessionId] });
      invalidateSessions();
    } catch (err) {
      setAgentError(errMsg(err));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateSessions, qc, sessionId]);

  const sendToOris = useCallback(async (text: string, profile: string, files: File[] = []) => {
    setAgentError("");
    let sid = sessionId;
    if (!sid) {
      try {
        const s = await createSessionM.mutateAsync(text.slice(0, 40));
        sid = s.id;
        setSessionId(sid);
        invalidateSessions();
      } catch (err) {
        setAgentError(errMsg(err));
        return;
      }
    }
    const chat = sid as string;

    const assistantId = `a-${Date.now()}`;
    patchMessages(chat, (list) => [
      ...list,
      { id: `u-${Date.now()}`, role: "user", content: text },
      { id: assistantId, role: "assistant", content: "" },
    ]);
    setAgentSending(true);

    const ctrl = new AbortController();
    streamAbortRef.current = ctrl;

    const setAssistant = (content: string) =>
      patchMessages(chat, (list) => list.map((m) => (m.id === assistantId ? { ...m, content } : m)));

    try {
      const fd = new FormData();
      fd.append("message", text);
      fd.append("context", JSON.stringify({ profile: profile || "general" }));
      for (const f of files || []) {
        fd.append("files", f);
      }

      const res = await fetch(`/api/oris/sessions/${encodeURIComponent(chat)}/messages/stream`, {
        method: "POST",
        headers: authHeaders(),
        body: fd,
        signal: ctrl.signal,
      });
      if (!res.ok) throw errorFromResponse(res, await res.text());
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
      // The server now holds the real transcript; replace the streamed copy.
      qc.invalidateQueries({ queryKey: ["session", chat] });
      invalidateJobs();
    } catch (err) {
      if (!(err instanceof Error && err.name === "AbortError")) setAgentError(errMsg(err, "Chat error"));
    } finally {
      setAgentSending(false);
      streamAbortRef.current = null;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateJobs, invalidateSessions, patchMessages, qc, sessionId]);

  const stopOris = useCallback(() => {
    streamAbortRef.current?.abort();
  }, []);

  const updateApiKey = useCallback((nextKey: string | null | undefined) => {
    const clean = (nextKey || "").trim();
    persistApiKey(clean);
    setApiKeyState(clean);
    message.success(clean ? "Access key saved in browser" : "Access key cleared");
  }, [message]);

  const switchInstance = useCallback((nextId: string) => {
    const clean = persistInstanceId(nextId);
    setInstanceIdState(clean);
    setApiKeyState(getApiKey());
    setSessionId(null);
    knownStatusRef.current = {};
    message.success(`Switched to instance "${clean}"`);
  }, [message]);

  const loadJobs = useCallback(() => invalidateJobs(), [invalidateJobs]);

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
    submitting: createJobM.isPending, validating: validateM.isPending,
    formError, wangpResult, submitJob, validateJob,
    cancelJob, retryJob, deleteJob,
    credSaving: saveCredM.isPending, bridgeTesting: bridgeM.isPending, bridgeResult,
    llmTesting: llmM.isPending, llmResult, testLlm,
    saveCredentials, testBridge,
    sessions, sessionId, setSessionId, messages, agentSending, agentError,
    newSession, deleteSession, sendToOris, stopOris,
    ...derived,
  };
}

export type AntwanCore = ReturnType<typeof useAntwanCore>;
