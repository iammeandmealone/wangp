// Clean API client for the Antwan FastAPI backend.

const API_KEY_STORAGE = "antwan.apiKey";

export function getApiKey() {
  try { return localStorage.getItem(API_KEY_STORAGE) || ""; } catch { return ""; }
}

export function setApiKey(key) {
  try {
    const clean = (key || "").trim();
    if (clean) localStorage.setItem(API_KEY_STORAGE, clean);
    else localStorage.removeItem(API_KEY_STORAGE);
  } catch { /* ignore */ }
}

export function authHeaders(extra = {}) {
  const key = getApiKey();
  return key ? { ...extra, "X-API-Key": key } : { ...extra };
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

export const api = {
  health: () => apiJson("/api/health"),
  models: () => apiJson("/api/models"),
  templates: () => apiJson("/api/oris/templates"),
  credentials: () => apiJson("/api/credentials"),
  saveCredentials: (payload) =>
    apiJson("/api/credentials", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  testColabBridge: () => apiJson("/api/credentials/test-colab", { method: "POST" }),
  jobs: (limit = 200) => apiJson(`/api/jobs?limit=${limit}`),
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
