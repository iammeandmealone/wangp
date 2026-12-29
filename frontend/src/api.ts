// Typed API client for the Antwan FastAPI backend.
import type {
  Credentials, Health, Job, ModelInfo, NodeBlock, NodeCheck, NodeGraph, NodeRun,
  NodeKinds, OrisSession, OrisTemplate, Preset,
} from "./types";

const INSTANCE_STORAGE = "antwan.instanceId";
const DEFAULT_INSTANCE = "default";

export function getInstanceId(): string {
  try { return localStorage.getItem(INSTANCE_STORAGE) || DEFAULT_INSTANCE; } catch { return DEFAULT_INSTANCE; }
}

export function setInstanceId(id: string | null | undefined): string {
  try {
    const clean = (id || "").trim().replace(/[^a-zA-Z0-9_-]/g, "") || DEFAULT_INSTANCE;
    localStorage.setItem(INSTANCE_STORAGE, clean);
    return clean;
  } catch {
    return DEFAULT_INSTANCE;
  }
}

function apiKeyStorageKey(): string {
  return `antwan.${getInstanceId()}.apiKey`;
}

export function getApiKey(): string {
  try { return localStorage.getItem(apiKeyStorageKey()) || ""; } catch { return ""; }
}

export function setApiKey(key: string | null | undefined): void {
  try {
    const clean = (key || "").trim();
    if (clean) localStorage.setItem(apiKeyStorageKey(), clean);
    else localStorage.removeItem(apiKeyStorageKey());
  } catch { /* ignore */ }
}

export function authHeaders(extra: HeadersInit = {}): Record<string, string> {
  const key = getApiKey();
  const headers: Record<string, string> = { ...(extra as Record<string, string>), "X-Instance-Id": getInstanceId() };
  if (key) headers["X-API-Key"] = key;
  return headers;
}

/**
 * The queue worker writes `succeeded`; the studio UI speaks `completed`
 * (Jobs filters, Gallery, Oris "Attach latest"). Normalize once, at the API
 * boundary, so every view agrees, and keep the raw value for anything that
 * needs the worker's exact word.
 */
export function normalizeJob<T extends { status?: string }>(job: T): T & { status_raw?: string } {
  if (!job || typeof job !== "object") return job as T & { status_raw?: string };
  const status = job.status === "succeeded" ? "completed" : job.status;
  return { ...job, status, status_raw: job.status };
}

export function normalizeJobs(list: unknown): Job[] {
  return (Array.isArray(list) ? list : []).map((j) => normalizeJob(j as Job));
}

/** Ask (once, from a user gesture) so finished videos can alert you. */
export function ensureNotifyPermission(): NotificationPermission | "unsupported" {
  try {
    if (typeof Notification === "undefined") return "unsupported";
    if (Notification.permission === "default") {
      Notification.requestPermission().catch(() => {});
    }
    return Notification.permission;
  } catch {
    return "unsupported";
  }
}

export function pushBrowserNotification(title: string, body: string): boolean {
  try {
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return false;
    new Notification(title, { body });
    return true;
  } catch {
    return false;
  }
}

export async function apiJson<T = unknown>(url: string, opts: RequestInit = {}): Promise<T> {
  const res = await fetch(url, {
    ...opts,
    headers: authHeaders(opts.headers),
  });
  const text = await res.text();
  let data: { detail?: unknown; message?: unknown } | null = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!res.ok) {
    const msg = data?.detail || data?.message || text || `Request failed (${res.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data as T;
}

function jsonBody(method: string, payload: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
}

export const api = {
  health: () => apiJson<Health>("/api/health"),
  models: () => apiJson<ModelInfo[] | { models?: ModelInfo[] }>("/api/models"),
  presets: () => apiJson<Preset[] | Record<string, unknown>>("/api/presets"),
  templates: () => apiJson<OrisTemplate[] | { templates?: OrisTemplate[] }>("/api/oris/templates"),
  nodeKinds: () => apiJson<{ kinds?: NodeKinds; max_blocks?: number }>("/api/nodes/kinds"),
  nodeCheck: (blocks: NodeBlock[]) => apiJson<NodeCheck>("/api/nodes/check", jsonBody("POST", { blocks })),
  nodeGraphs: () => apiJson<{ graphs?: NodeGraph[] }>("/api/nodes/graphs"),
  nodeGraph: (id: string) => apiJson<NodeGraph>(`/api/nodes/graphs/${encodeURIComponent(id)}`),
  nodeSave: ({ id, name, blocks }: { id?: string | null; name: string; blocks: NodeBlock[] }) =>
    apiJson<{ graph: NodeGraph; check: NodeCheck }>("/api/nodes/graphs", jsonBody("POST", { id: id || null, name, blocks })),
  nodeDelete: (id: string) => apiJson<unknown>(`/api/nodes/graphs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  nodeStartRun: (id: string) => apiJson<NodeRun>(`/api/nodes/graphs/${encodeURIComponent(id)}/run`, { method: "POST" }),
  nodeRun: (id: string) => apiJson<NodeRun>(`/api/nodes/runs/${encodeURIComponent(id)}`),
  nodeOutputUrl: (id: string) => `/api/nodes/runs/${encodeURIComponent(id)}/output`,
  credentials: () => apiJson<Credentials>("/api/credentials"),
  saveCredentials: (payload: Record<string, unknown>) =>
    apiJson<Credentials>("/api/credentials", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  testColabBridge: () => apiJson<Record<string, unknown>>("/api/credentials/test-colab", { method: "POST" }),
  jobs: (limit = 200) => apiJson<Job[] | { jobs?: Job[] }>(`/api/jobs?limit=${limit}`).then((d) =>
    normalizeJobs(Array.isArray(d) ? d : d?.jobs || [])),
  job: (id: string) => apiJson<Job>(`/api/jobs/${id}`).then((j) => normalizeJob(j)),
  createJob: (formData: FormData) => apiJson<Job>("/api/jobs", { method: "POST", body: formData }),
  cancelJob: (id: string) => apiJson<Job>(`/api/jobs/${id}/cancel`, { method: "POST" }),
  retryJob: (id: string) => apiJson<Job>(`/api/jobs/${id}/retry`, { method: "POST" }),
  deleteJob: (id: string) => apiJson<unknown>(`/api/jobs/${id}`, { method: "DELETE" }),
  validateWangp: (formData: FormData) => apiJson<Record<string, unknown>>("/api/wangp/dry-run", { method: "POST", body: formData }),
  sessions: () => apiJson<OrisSession[] | { sessions?: OrisSession[] }>("/api/oris/sessions"),
  session: (id: string) => apiJson<OrisSession>(`/api/oris/sessions/${id}`),
  createSession: (title: string) =>
    apiJson<OrisSession>("/api/oris/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    }),
  deleteSession: (id: string) => apiJson<unknown>(`/api/oris/sessions/${id}`, { method: "DELETE" }),
};
