// Typed API client for the Antwan FastAPI backend.
import type {
  Credentials, Health, Job, ModelInfo, NodeBlock, NodeCheck, NodeGraph, NodeRun,
  AdminOverview, AdminUser, AuditEvent, NodeKinds, OrisSession, OrisTemplate,
  PipelineBundleStatus, PlanInfo, Preset, ShowcaseJob, Subscription, UsageDay,
  User,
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

const TOKEN_STORAGE = "antwan.token";

export function getToken(): string {
  try { return localStorage.getItem(TOKEN_STORAGE) || ""; } catch { return ""; }
}

export function setToken(token: string | null | undefined): void {
  try {
    const clean = (token || "").trim();
    if (clean) localStorage.setItem(TOKEN_STORAGE, clean);
    else localStorage.removeItem(TOKEN_STORAGE);
  } catch { /* ignore */ }
}

export function authHeaders(extra: HeadersInit = {}): Record<string, string> {
  const key = getApiKey();
  const token = getToken();
  const headers: Record<string, string> = { ...(extra as Record<string, string>), "X-Instance-Id": getInstanceId() };
  if (key) headers["X-API-Key"] = key;
  if (token) headers.Authorization = `Bearer ${token}`;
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

export const AUTH_REQUIRED_EVENT = "antwan:auth-required";
export const API_ERROR_EVENT = "antwan:api-error";

export interface FieldError { loc: string; msg: string }

/** A failed API call, with what the UI needs to explain it. */
export class ApiError extends Error {
  status: number;
  code: string;
  requestId?: string;
  fields?: FieldError[];
  /** True for failures worth retrying (network drop, gateway/timeout). */
  retryable: boolean;

  constructor(message: string, opts: { status?: number; code?: string; requestId?: string; fields?: FieldError[]; retryable?: boolean } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = opts.status ?? 0;
    this.code = opts.code ?? "error";
    this.requestId = opts.requestId;
    this.fields = opts.fields;
    this.retryable = opts.retryable ?? false;
  }
}

const NETWORK_MESSAGE = "Can't reach the studio server. Check your connection and try again.";
const RETRY_STATUS = new Set([502, 503, 504]);
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const FRIENDLY_BY_STATUS: Record<number, string> = {
  400: "That request wasn't valid.",
  401: "This studio needs an access key. Add it in Setup.",
  403: "You don't have access to that.",
  404: "That item no longer exists.",
  409: "That conflicts with the current state. Refresh and try again.",
  413: "That file is too large.",
  429: "Too many requests. Wait a moment and try again.",
  502: "The studio's GPU link is unavailable right now.",
  503: "The studio is temporarily unavailable.",
  504: "The studio took too long to respond. Try again.",
};

/** Build an ApiError from a failed response body (FastAPI detail or the unified error shape). */
export function errorFromResponse(res: Response, text: string): ApiError {
  let data: { detail?: unknown; error?: { code?: string; message?: string; request_id?: string; fields?: FieldError[] } } | null = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  const requestId = data?.error?.request_id || res.headers.get("X-Request-ID") || undefined;
  const serverMessage =
    data?.error?.message ||
    (typeof data?.detail === "string" ? data.detail : "");
  const status = res.status;
  // 422 and other 4xx messages from the server are specific: show them. Generic ones get our wording.
  const message = status >= 500 || !serverMessage || status === 401 || status === 404
    ? (FRIENDLY_BY_STATUS[status] || serverMessage || `Request failed (${status}).`)
    : serverMessage;
  return new ApiError(message, {
    status,
    code: data?.error?.code || (status === 401 ? "unauthorized" : `http_${status}`),
    requestId,
    fields: data?.error?.fields,
    retryable: RETRY_STATUS.has(status),
  });
}

/** Text for a toast or inline alert. Server errors also carry a reference id for support. */
export function friendlyError(err: unknown, fallback = "Something went wrong."): string {
  if (err instanceof ApiError) {
    if (err.status >= 500 && err.requestId) return `${err.message} (ref ${err.requestId.slice(0, 8)})`;
    return err.message;
  }
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

export async function apiJson<T = unknown>(url: string, opts: RequestInit = {}): Promise<T> {
  const method = (opts.method || "GET").toUpperCase();
  // Reads are safe to retry on a blip; writes are not, so a job is never queued twice.
  const attempts = method === "GET" ? 3 : 1;
  for (let attempt = 0; ; attempt++) {
    const last = attempt + 1 >= attempts;
    let res: Response;
    try {
      res = await fetch(url, { ...opts, headers: authHeaders(opts.headers) });
    } catch (err) {
      if (err instanceof Error && err.name === "AbortError") throw err;
      if (!last) { await sleep(400 * 2 ** attempt); continue; }
      throw new ApiError(NETWORK_MESSAGE, { code: "network", retryable: true });
    }
    const text = await res.text();
    if (res.ok) {
      try { return (text ? JSON.parse(text) : null) as T; } catch { return null as T; }
    }
    if (RETRY_STATUS.has(res.status) && !last) { await sleep(400 * 2 ** attempt); continue; }
    const error = errorFromResponse(res, text);
    if (error.status === 401) window.dispatchEvent(new CustomEvent(AUTH_REQUIRED_EVENT));
    throw error;
  }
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
  register: (email: string, password: string) =>
    apiJson<{ token: string; user: User }>("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  login: (email: string, password: string) =>
    apiJson<{ token: string; user: User }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  me: () => apiJson<{ user: User }>("/api/auth/me"),
  logout: () => apiJson<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  changePassword: (currentPassword: string, newPassword: string) =>
    apiJson<{ token: string; user: User }>("/api/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),
  changeEmail: (currentPassword: string, newEmail: string) =>
    apiJson<{ user: User }>("/api/auth/change-email", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_email: newEmail }),
    }),
  verifyEmail: (token: string) =>
    apiJson<{ ok: boolean }>("/api/auth/verify-email", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),
  resendVerification: (email: string) =>
    apiJson<{ ok: boolean }>("/api/auth/resend-verification", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
  forgotPassword: (email: string) =>
    apiJson<{ ok: boolean }>("/api/auth/forgot-password", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
  resetPassword: (token: string, password: string) =>
    apiJson<{ ok: boolean }>("/api/auth/reset-password", {
      method: "POST",
      body: JSON.stringify({ token, password }),
    }),
  plans: () => apiJson<{ plans: PlanInfo[] }>("/api/billing/plans"),
  subscription: () => apiJson<Subscription>("/api/billing/subscription"),
  subscribe: (plan: string) =>
    apiJson<Subscription>("/api/billing/subscribe", {
      method: "POST",
      body: JSON.stringify({ plan }),
    }),
  cancelBilling: () => apiJson<Subscription>("/api/billing/cancel", { method: "POST" }),
  usageHistory: (days = 7) =>
    apiJson<{ days: UsageDay[] }>(`/api/billing/usage-history?days=${days}`),
  adminUsers: () => apiJson<{ users: AdminUser[] }>("/api/admin/users"),
  adminOverview: () => apiJson<AdminOverview>("/api/admin/overview"),
  adminSetPlan: (userId: number, plan: string) =>
    apiJson<Subscription>(`/api/admin/users/${userId}/plan`, {
      method: "POST",
      body: JSON.stringify({ plan }),
    }),
  adminDisable: (userId: number) =>
    apiJson<{ ok: boolean }>(`/api/admin/users/${userId}/disable`, { method: "POST" }),
  adminEnable: (userId: number) =>
    apiJson<{ ok: boolean }>(`/api/admin/users/${userId}/enable`, { method: "POST" }),
  adminAudit: (limit = 20) =>
    apiJson<{ events: AuditEvent[] }>(`/api/admin/audit?limit=${limit}`),
  models: () => apiJson<ModelInfo[] | { models?: ModelInfo[] }>("/api/models"),
  presets: () => apiJson<Preset[] | Record<string, unknown>>("/api/presets"),
  templates: () => apiJson<OrisTemplate[] | { templates?: OrisTemplate[] }>("/api/oris/templates"),
  nodeKinds: () => apiJson<{ kinds?: NodeKinds; max_blocks?: number }>("/api/nodes/kinds"),
  nodeCheck: (blocks: NodeBlock[]) => apiJson<NodeCheck>("/api/nodes/check", jsonBody("POST", { blocks })),
  nodeGraphs: () => apiJson<{ graphs?: NodeGraph[] }>("/api/nodes/graphs"),
  nodeGraph: (id: string) => apiJson<NodeGraph>(`/api/nodes/graphs/${encodeURIComponent(id)}`),
  nodeSave: ({ id, name, blocks, schedule_cron, schedule_enabled }: {
    id?: string | null; name: string; blocks: NodeBlock[];
    schedule_cron?: string; schedule_enabled?: boolean;
  }) =>
    apiJson<{ graph: NodeGraph; check: NodeCheck }>("/api/nodes/graphs", jsonBody("POST", {
      id: id || null, name, blocks,
      ...(schedule_cron !== undefined ? { schedule_cron } : {}),
      ...(schedule_enabled !== undefined ? { schedule_enabled } : {}),
    })),
  nodeDelete: (id: string) => apiJson<unknown>(`/api/nodes/graphs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  nodeStartRun: (id: string) => apiJson<NodeRun>(`/api/nodes/graphs/${encodeURIComponent(id)}/run`, { method: "POST" }),
  nodeRun: (id: string) => apiJson<NodeRun>(`/api/nodes/runs/${encodeURIComponent(id)}`),
  nodeOutputUrl: (id: string) => `/api/nodes/runs/${encodeURIComponent(id)}/output`,
  /** Served file for one job output (jobs list exposes output basenames). */
  jobOutputUrl: (id: string, name: string) => `/api/jobs/${encodeURIComponent(id)}/files/${encodeURIComponent(name)}`,
  publicJobUrl: (id: string) => `/s/${encodeURIComponent(id)}`,
  modelUrl: (modelType: string) => `/models/${encodeURIComponent(modelType)}`,
  publicJobFileUrl: (id: string, name: string) => `/api/public/jobs/${encodeURIComponent(id)}/files/${encodeURIComponent(name)}`,
  setJobShare: (id: string, pub: boolean) =>
    apiJson<{ id: string; is_public: boolean }>(`/api/jobs/${encodeURIComponent(id)}/share`, {
      method: "POST",
      body: JSON.stringify({ public: pub }),
    }),
  publicJobs: (limit = 24, modelType?: string) =>
    apiJson<{ jobs: ShowcaseJob[] }>(
      `/api/public/jobs?limit=${limit}${modelType ? `&model_type=${encodeURIComponent(modelType)}` : ""}`,
    ),
  publicJob: (id: string) => apiJson<ShowcaseJob>(`/api/public/jobs/${encodeURIComponent(id)}`),
  credentials: () => apiJson<Credentials>("/api/credentials"),
  saveCredentials: (payload: Record<string, unknown>) =>
    apiJson<Credentials>("/api/credentials", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  testColabBridge: () => apiJson<Record<string, unknown>>("/api/credentials/test-colab", { method: "POST" }),
  pipelineBundleInstall: (url?: string) =>
    apiJson<PipelineBundleStatus>("/api/pipeline-bundle/install", jsonBody("POST", url ? { url } : {})),
  pipelineBundleStatus: () => apiJson<PipelineBundleStatus>("/api/pipeline-bundle/status"),
  testLlm: () => apiJson<Record<string, unknown>>("/api/credentials/test-llm", { method: "POST" }),
  jobs: (limit = 200) => apiJson<Job[] | { jobs?: Job[] }>(`/api/jobs?limit=${limit}`).then((d) =>
    normalizeJobs(Array.isArray(d) ? d : d?.jobs || [])),
  job: (id: string) => apiJson<Job>(`/api/jobs/${encodeURIComponent(id)}`).then((j) => normalizeJob(j)),
  createJob: (formData: FormData) => apiJson<Job>("/api/jobs", { method: "POST", body: formData }),
  cancelJob: (id: string) => apiJson<Job>(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  retryJob: (id: string) => apiJson<Job>(`/api/jobs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  deleteJob: (id: string) => apiJson<unknown>(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  validateWangp: (formData: FormData) => apiJson<Record<string, unknown>>("/api/wangp/validate", { method: "POST", body: formData }),
  sessions: () => apiJson<OrisSession[] | { sessions?: OrisSession[] }>("/api/oris/sessions"),
  session: (id: string) => apiJson<OrisSession>(`/api/oris/sessions/${encodeURIComponent(id)}`),
  createSession: (title: string) =>
    apiJson<OrisSession>("/api/oris/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    }),
  deleteSession: (id: string) => apiJson<unknown>(`/api/oris/sessions/${encodeURIComponent(id)}`, { method: "DELETE" }),
};
