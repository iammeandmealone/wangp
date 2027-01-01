import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MessageInstance } from "antd/es/message/interface";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api, authHeaders, ensureNotifyPermission, errorFromResponse, friendlyError, getApiKey, getInstanceId,
  normalizeJobs, openMediaSession, pushBrowserNotification,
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

export interface ComposerDraft {
  input: string;
  profile: string;
  files: File[];
}

// Fallback for the backend's per-message attachment cap: the live value
// arrives in health.limits (config.MAX_AGENT_UPLOAD_FILES) so a server that
// raises the cap does not need a frontend release.
const DEFAULT_MAX_DRAFT_FILES = 10;
const PENDING_DRAFT_KEY = "__new__";  // draft typed before any session exists
const EMPTY_DRAFT: ComposerDraft = { input: "", profile: "general", files: [] };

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
  // Single-flight guard for every write: buttons show spinners from the
  // mutations' isPending flags, but handlers can also be invoked directly
  // (double-clicks, keyboard shortcuts, App-level actions). A ref Set keyed
  // by action (stable across renders, unlike isPending snapshots) makes
  // each write single-flight; job actions key by job so different jobs
  // can still act in parallel.
  const inFlightRef = useRef<Set<string>>(new Set());
  const guard = (key: string) => {
    if (inFlightRef.current.has(key)) return false;
    inFlightRef.current.add(key);
    return true;
  };
  const release = (key: string) => { inFlightRef.current.delete(key); };

  const [sessionId, setSessionId] = useState<string | null>(null);
  // Composer drafts (text/profile/attachments) live here, keyed by session,
  // so they survive leaving the Oris page and switching between the
  // full-page chat and the copilot panel (both mount unmounting views).
  const [drafts, setDrafts] = useState<Record<string, ComposerDraft>>({});
  const [liveJobs, setLiveJobs] = useState(false);
  const [formError, setFormError] = useState("");
  const [wangpResult, setWangpResult] = useState<WangpResult | null>(null);
  const [bridgeResult, setBridgeResult] = useState<BridgeResult | null>(null);
  const [llmResult, setLlmResult] = useState<LlmResult | null>(null);
  const [agentError, setAgentError] = useState("");
  const [agentSending, setAgentSending] = useState(false);

  // Returning visitors: refresh the media cookie (it expires) on load.
  useEffect(() => { void openMediaSession(); }, []);

  // The media cookie lives 12 h server-side, and nothing in a <video src> can
  // report a 401 back to React. Re-issue it well inside that window, and again
  // whenever the tab comes back to the foreground, so a studio left open
  // overnight does not start "losing" renders.
  useEffect(() => {
    const refresh = () => { if (!document.hidden) void openMediaSession(); };
    const timer = setInterval(refresh, 4 * 60 * 60 * 1000);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, []);

  // Abort an in-flight chat stream on unmount so the server stops
  // generating a reply nobody is reading.
  useEffect(() => () => { streamAbortRef.current?.abort(); }, []);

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
  const maxDraftFiles =
    Number(health?.limits?.max_agent_files) > 0
      ? Number(health?.limits?.max_agent_files)
      : DEFAULT_MAX_DRAFT_FILES;
  const maxUploadMb = Number(health?.limits?.max_upload_mb) || 512;

  /** Move a pre-session draft into its real session bucket, once. */
  const claimPendingDraft = useCallback((id: string) => {
    setDrafts((prev) => {
      const pending = prev[PENDING_DRAFT_KEY];
      if (!pending) return prev;
      const next = { ...prev };
      delete next[PENDING_DRAFT_KEY];
      next[id] = pending;
      return next;
    });
  }, []);

  const draftKey = sessionId || PENDING_DRAFT_KEY;
  const activeDraft = drafts[draftKey] ?? EMPTY_DRAFT;
  const setDraftInput = (input: string) =>
    setDrafts((prev) => ({ ...prev, [draftKey]: { ...(prev[draftKey] ?? EMPTY_DRAFT), input } }));
  const setDraftProfile = (profile: string) =>
    setDrafts((prev) => ({ ...prev, [draftKey]: { ...(prev[draftKey] ?? EMPTY_DRAFT), profile } }));
  /** Attach files: deduped by name+size+mtime and capped (store boundary,
   *  so every entry point — picker, paste, attach-latest — is covered). */
  const addDraftFiles = (incoming: File[]): number => {
    if (!incoming.length) return 0;
    const keyOf = (f: File) => `${f.name}:${f.size}:${f.lastModified}`;
    const seen = new Set(activeDraft.files.map(keyOf));
    const accepted: File[] = [];
    for (const f of incoming) {
      // Reject before the upload: the server would 413 the whole message.
      if (f.size > maxUploadMb * 1024 * 1024) {
        const sizeMb = Math.round((f.size / 1024 / 1024) * 10) / 10;
        message.warning(`${f.name} is ${sizeMb} MB — the studio accepts up to ${maxUploadMb} MB per file.`);
        continue;
      }
      const k = keyOf(f);
      if (seen.has(k)) continue;
      seen.add(k);
      accepted.push(f);
    }
    const room = Math.max(0, maxDraftFiles - activeDraft.files.length);
    const added = accepted.slice(0, room);
    if (added.length < incoming.length) {
      message.warning(accepted.length === 0
        ? "That file is already attached"
        : `Chat attachments are limited to ${maxDraftFiles} files`);
    }
    if (added.length) {
      setDrafts((prev) => {
        const cur = prev[draftKey] ?? EMPTY_DRAFT;
        const roomNow = Math.max(0, maxDraftFiles - cur.files.length);
        const filesNow = added.slice(0, roomNow);
        if (!filesNow.length) return prev;
        return { ...prev, [draftKey]: { ...cur, files: [...cur.files, ...filesNow] } };
      });
    }
    return added.length;
  };
  const removeDraftFile = (index: number) =>
    setDrafts((prev) => {
      const cur = prev[draftKey] ?? EMPTY_DRAFT;
      return { ...prev, [draftKey]: { ...cur, files: cur.files.filter((_, i) => i !== index) } };
    });
  /** After sending: clear text+attachments, keep the chosen profile. */
  const clearDraft = () =>
    setDrafts((prev) => {
      const cur = prev[draftKey];
      if (!cur) return prev;
      return { ...prev, [draftKey]: { ...cur, input: "", files: [] } };
    });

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
  // the 5 s poll above is the fallback while dropped streams reconnect with
  // exponential backoff (a proxy timeout must not kill live updates forever).
  useEffect(() => {
    let alive = true;
    let retry = 0;
    let current: AbortController | null = null;
    const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
    (async () => {
      while (alive) {
        const ctrl = new AbortController();
        current = ctrl;
        try {
          const res = await fetch("/api/jobs/stream", {
            headers: authHeaders(),
            signal: ctrl.signal,
          });
          if (!res.ok || !res.body) throw new Error("jobs stream unavailable");
          setLiveJobs(true);
          retry = 0;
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
          // Stream blocked/dropped — back off and reconnect below; the 5 s
          // poll keeps the studio correct in the meantime.
        }
        if (!alive) break;
        setLiveJobs(false);
        retry = Math.min(retry + 1, 6);
        await sleep(Math.min(30_000, 1000 * 2 ** retry));
      }
    })();
    return () => { alive = false; current?.abort(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instanceId, apiKey, qc]);

  // Open the first chat once the list loads.
  useEffect(() => {
    if (!sessionId && sessions.length > 0) {
      claimPendingDraft(sessions[0].id);
      setSessionId(sessions[0].id);
    }
  }, [sessionId, sessions, claimPendingDraft]);

  // Alert on transitions we missed while away (queued/running -> terminal).
  useEffect(() => {
    const prev = knownStatusRef.current;
    const next: Record<string, string> = {};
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
      next[j.id] = j.status;
    }
    knownStatusRef.current = next;  // prune jobs that left the list (bounded memory)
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
    if (!guard("createJob")) return false;  // already creating: never queue twice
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
    } finally {
      release("createJob");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateJobs, message]);

  const validateJob = useCallback(async (formData: FormData) => {
    if (!guard("validate")) return;
    setFormError("");
    setWangpResult(null);
    try {
      setWangpResult(await validateM.mutateAsync(formData) as WangpResult);
    } catch (err) {
      setFormError(errMsg(err, "Validation failed"));
    } finally {
      release("validate");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const runJobAction = useCallback(async (kind: "cancel" | "retry" | "delete", id: string, ok: string) => {
    const key = `job:${kind}:${id}`;
    if (!guard(key)) return;
    try {
      await jobActionM.mutateAsync({ kind, id });
      message.success(ok);
      invalidateJobs();
    } catch (err) {
      message.error(errMsg(err));
    } finally {
      release(key);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateJobs, message]);

  const cancelJob = useCallback((id: string) => runJobAction("cancel", id, "Cancelled"), [runJobAction]);
  const retryJob = useCallback((id: string) => runJobAction("retry", id, "Queued retry"), [runJobAction]);
  const deleteJob = useCallback((id: string) => runJobAction("delete", id, "Deleted"), [runJobAction]);

  // Returns whether the save landed, so callers that chain an action on
  // the saved config (Setup's test buttons) don't probe stale values.
  const saveCredentials = useCallback(async (payload: Record<string, unknown>): Promise<boolean> => {
    if (!guard("saveCred")) return false;
    try {
      await saveCredM.mutateAsync(payload);
      message.success("Saved and applied");
      qc.invalidateQueries({ queryKey: ["health"] });
      qc.invalidateQueries({ queryKey: ["credentials"] });
      return true;
    } catch (err) {
      message.error(errMsg(err, "Failed to save"));
      return false;
    } finally {
      release("saveCred");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qc, message]);

  const testBridge = useCallback(async () => {
    if (!guard("bridge")) return;
    setBridgeResult(null);
    try {
      setBridgeResult(await bridgeM.mutateAsync() as BridgeResult);
    } catch (err) {
      setBridgeResult({ ok: false, detail: errMsg(err) });
    } finally {
      release("bridge");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const testLlm = useCallback(async () => {
    if (!guard("llm")) return;
    setLlmResult(null);
    try {
      const r = await llmM.mutateAsync() as Record<string, unknown>;
      const ok = r.ok === true;
      const model = String(r.model || "");
      const ms = typeof r.latency_ms === "number" ? ` in ${r.latency_ms} ms` : "";
      setLlmResult({ ok, detail: ok ? `${model} answered${ms}.` : String(r.error || "No response from the model.") });
    } catch (err) {
      setLlmResult({ ok: false, detail: errMsg(err) });
    } finally {
      release("llm");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const newSession = useCallback(async () => {
    if (!guard("newSession")) return;
    try {
      const s = await createSessionM.mutateAsync("New chat");
      await invalidateSessions();
      if (s?.id) {
        claimPendingDraft(s.id);
        setSessionId(s.id);
      }
    } catch (err) {
      setAgentError(errMsg(err));
    } finally {
      release("newSession");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateSessions, claimPendingDraft]);

  const deleteSession = useCallback(async () => {
    if (!sessionId || !guard("deleteSession")) return;
    try {
      await deleteSessionM.mutateAsync(sessionId);
      setDrafts((prev) => {
        if (!(sessionId in prev)) return prev;
        const next = { ...prev };
        delete next[sessionId];
        return next;
      });
      setSessionId(null);
      qc.removeQueries({ queryKey: ["session", sessionId] });
      invalidateSessions();
    } catch (err) {
      setAgentError(errMsg(err));
    } finally {
      release("deleteSession");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invalidateSessions, qc, sessionId]);

  const sendToOris = useCallback(async (text: string, profile: string, files: File[] = []) => {
    if (!guard("chat")) return;
    setAgentError("");
    let sid = sessionId;
    if (!sid) {
      try {
        const s = await createSessionM.mutateAsync(text.slice(0, 40));
        sid = s.id;
        claimPendingDraft(sid);
        setSessionId(sid);
        invalidateSessions();
      } catch (err) {
        setAgentError(errMsg(err));
        release("chat");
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
      // The optimistic bubbles must not outlive a failed/aborted send (Stop
      // button, network drop): the server transcript — user message kept,
      // reply stopped — is the truth, so resync from it.
      qc.invalidateQueries({ queryKey: ["session", chat] });
    } finally {
      setAgentSending(false);
      streamAbortRef.current = null;
      release("chat");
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
    void openMediaSession();
    setDrafts({});  // drafts belong to the old key's scope
    knownStatusRef.current = {};  // completion alerts restart cleanly per scope
    message.success(clean ? "Access key saved in browser" : "Access key cleared");
  }, [message]);

  const switchInstance = useCallback((nextId: string) => {
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    setAgentSending(false);
    const clean = persistInstanceId(nextId);
    setInstanceIdState(clean);
    setApiKeyState(getApiKey());
    void openMediaSession();  // the media cookie is per key: re-issue for this instance
    setSessionId(null);
    setDrafts({});  // drafts belong to the old instance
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
    sessions, sessionsLoading: sessionsQ.isPending, sessionId, setSessionId, messages, agentSending, agentError,
    newSession, deleteSession, sendToOris, stopOris, maxDraftFiles,
    draftInput: activeDraft.input, draftProfile: activeDraft.profile, draftFiles: activeDraft.files,
    setDraftInput, setDraftProfile, addDraftFiles, removeDraftFile, clearDraft,
    ...derived,
  };
}

export type AntwanCore = ReturnType<typeof useAntwanCore>;
