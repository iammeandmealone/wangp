// Clean API client for the Antwan FastAPI backend.

const INSTANCE_STORAGE = "antwan.instanceId";
const DEFAULT_INSTANCE = "default";

export function getInstanceId() {
  try { return localStorage.getItem(INSTANCE_STORAGE) || DEFAULT_INSTANCE; } catch { return DEFAULT_INSTANCE; }
}

export function setInstanceId(id) {
  try {
    const clean = (id || "").trim().replace(/[^a-zA-Z0-9_-]/g, "") || DEFAULT_INSTANCE;
    localStorage.setItem(INSTANCE_STORAGE, clean);
    return clean;
  } catch {
    return DEFAULT_INSTANCE;
  }
}

function apiKeyStorageKey() {
  return `antwan.${getInstanceId()}.apiKey`;
}

export function getApiKey() {
  try { return localStorage.getItem(apiKeyStorageKey()) || ""; } catch { return ""; }
}

export function setApiKey(key) {
  try {
    const clean = (key || "").trim();
    if (clean) localStorage.setItem(apiKeyStorageKey(), clean);
    else localStorage.removeItem(apiKeyStorageKey());
  } catch { /* ignore */ }
}

export function authHeaders(extra = {}) {
  const key = getApiKey();
  const headers = { ...extra, "X-Instance-Id": getInstanceId() };
  if (key) headers["X-API-Key"] = key;
  return headers;
}

/**
 * The queue worker writes `succeeded`; the studio UI speaks `completed`
 * (Jobs filters, Gallery, Oris "Attach latest"). Normalize once, at the API
 * boundary, so every view agrees — and keep the raw value for anything that
 * needs the worker's exact word.
 */
export function normalizeJob(job) {
  if (!job || typeof job !== "object") return job;
  const status = job.status === "succeeded" ? "completed" : job.status;
  return { ...job, status, status_raw: job.status };
}

export function normalizeJobs(list) {
  return (Array.isArray(list) ? list : []).map(normalizeJob);
}

/** Ask (once, from a user gesture) so finished videos can alert you. */
export function ensureNotifyPermission() {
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

export function pushBrowserNotification(title, body) {
  try {
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return false;
    new Notification(title, { body });
    return true;
  } catch {
    return false;
  }
}

export async function apiJson(url, opts = {}) {
  const res = await fetch(url, {
    ...opts,
    headers: authHeaders(opts.headers),
  });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!res.ok) {
    const msg = data?.detail || data?.message || text || `Request failed (${res.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

function jsonBody(method, payload) {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
}

export const api = {
  health: () => apiJson("/api/health"),
  models: () => apiJson("/api/models"),
  presets: () => apiJson("/api/presets"),
  templates: () => apiJson("/api/oris/templates"),
  nodeKinds: () => apiJson("/api/nodes/kinds"),
  nodeCheck: (blocks) => apiJson("/api/nodes/check", jsonBody("POST", { blocks })),
  nodeGraphs: () => apiJson("/api/nodes/graphs"),
  nodeGraph: (id) => apiJson(`/api/nodes/graphs/${encodeURIComponent(id)}`),
  nodeSave: ({ id, name, blocks }) =>
    apiJson("/api/nodes/graphs", jsonBody("POST", { id: id || null, name, blocks })),
  nodeDelete: (id) => apiJson(`/api/nodes/graphs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  nodeStartRun: (id) => apiJson(`/api/nodes/graphs/${encodeURIComponent(id)}/run`, { method: "POST" }),
  nodeRun: (id) => apiJson(`/api/nodes/runs/${encodeURIComponent(id)}`),
  nodeOutputUrl: (id) => `/api/nodes/runs/${encodeURIComponent(id)}/output`,
  credentials: () => apiJson("/api/credentials"),
  saveCredentials: (payload) =>
    apiJson("/api/credentials", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  testColabBridge: () => apiJson("/api/credentials/test-colab", { method: "POST" }),
  jobs: (limit = 200) => apiJson(`/api/jobs?limit=${limit}`).then((d) =>
    normalizeJobs(Array.isArray(d) ? d : d?.jobs || [])),
  job: (id) => apiJson(`/api/jobs/${id}`).then(normalizeJob),
  createJob: (formData) => apiJson("/api/jobs", { method: "POST", body: formData }),
  cancelJob: (id) => apiJson(`/api/jobs/${id}/cancel`, { method: "POST" }),
  retryJob: (id) => apiJson(`/api/jobs/${id}/retry`, { method: "POST" }),
  deleteJob: (id) => apiJson(`/api/jobs/${id}`, { method: "DELETE" }),
  validateWangp: (formData) => apiJson("/api/wangp/dry-run", { method: "POST", body: formData }),
  sessions: () => apiJson("/api/oris/sessions"),
  session: (id) => apiJson(`/api/oris/sessions/${id}`),
  createSession: (title) =>
    apiJson("/api/oris/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    }),
  deleteSession: (id) => apiJson(`/api/oris/sessions/${id}`, { method: "DELETE" }),
};
