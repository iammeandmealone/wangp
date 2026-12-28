"use strict";
const $ = (s) => document.querySelector(s);
const apiKey = () => $("#api_key").value.trim();
function headers() { const h = {}; if (apiKey()) h["X-API-Key"] = apiKey(); return h; }
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---- health + models -------------------------------------------------------
async function loadHealth() {
  try {
    const h = await (await fetch("/api/health")).json();
    const el = $("#health");
    if (h.mode === "fake") { el.className = "health fake"; el.textContent = "⚠ DEMO pipeline (fake) — set WANGP_MODE=cli/api on a GPU server"; }
    else { el.className = "health real"; el.textContent = `● WanGP pipeline: ${h.mode}${h.wangp_found ? "" : " (WanGP not found at WANGP_ROOT!)"}`; }
  } catch { $("#health").textContent = "backend unreachable"; }
}
async function loadModels() {
  try {
    const { models } = await (await fetch("/api/models")).json();
    $("#model-list").innerHTML = models.filter((m) => m.model_type)
      .map((m) => `<option value="${esc(m.model_type)}">${esc(m.name)}</option>`).join("");
  } catch {}
}

// ---- upload dropzone -------------------------------------------------------
const dropzone = $("#dropzone"), fileInput = $("#files");
dropzone.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", renderFiles);
["dragenter", "dragover"].forEach((e) => dropzone.addEventListener(e, (ev) => { ev.preventDefault(); dropzone.classList.add("drag"); }));
["dragleave", "drop"].forEach((e) => dropzone.addEventListener(e, (ev) => { ev.preventDefault(); dropzone.classList.remove("drag"); }));
dropzone.addEventListener("drop", (ev) => { fileInput.files = ev.dataTransfer.files; renderFiles(); });
function renderFiles() {
  $("#file-list").innerHTML = [...fileInput.files].map((f) => `<li>${esc(f.name)} (${(f.size / 1e6).toFixed(1)} MB)</li>`).join("");
}

// ---- create job ------------------------------------------------------------
$("#create-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const err = $("#form-error"); err.textContent = "";
  const fd = new FormData(ev.target);
  fd.delete("api_key");
  const settings = $("#settings").value.trim();
  fd.set("settings", settings || "{}");
  try { JSON.parse(fd.get("settings")); } catch { err.textContent = "Advanced settings is not valid JSON."; return; }
  $("#submit-btn").disabled = true;
  try {
    const res = await fetch("/api/jobs", { method: "POST", body: fd, headers: headers() });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
    $("#prompt").value = ""; fileInput.value = ""; renderFiles();
    await loadJobs();
  } catch (e) { err.textContent = e.message; }
  finally { $("#submit-btn").disabled = false; }
});

// ---- jobs ------------------------------------------------------------------
function playable(jobId, name) {
  const url = `/api/jobs/${jobId}/files/${encodeURIComponent(name)}`;
  if (/\.(mp4|webm|mov)$/i.test(name)) return `<video controls preload="metadata" src="${url}"></video>`;
  if (/\.(gif|png|jpe?g|webp)$/i.test(name)) return `<img alt="result" src="${url}">`;
  return "";
}

function renderJobs(jobs) {
  const box = $("#jobs");
  if (!jobs.length) { box.innerHTML = `<p class="empty">No jobs yet — create one on the left.</p>`; return; }
  box.innerHTML = jobs.map((j) => `
    <article class="job">
      <div class="job-head">
        <strong>${esc(j.mode)}</strong>
        <span class="pill ${esc(j.status)}">${esc(j.status)}${j.status === "running" || j.status === "queued" ? ` · ${j.progress}%` : ""}</span>
      </div>
      <p class="meta">${esc(j.prompt || "(no prompt)")} · ${esc(j.model_type || "model: —")} · ${esc(j.resolution)} · ${j.video_length}f · ${j.num_inference_steps} steps · seed ${j.seed}<br>
      ${esc(j.stage || "")} · ${new Date(j.created_at).toLocaleString()}${j.input_names?.length ? `<br>input: ${j.input_names.map(esc).join(", ")}` : ""}</p>
      ${(j.status === "running" || j.status === "queued") ? `<div class="bar"><i style="width:${j.progress}%"></i></div>` : ""}
      ${j.error ? `<p class="error">${esc(j.error)}</p>` : ""}
      ${(j.output_names || []).map((n) => playable(j.id, n)).join("")}
      <div class="job-actions">
        ${(j.output_names || []).map((n) => `<a href="/api/jobs/${j.id}/files/${encodeURIComponent(n)}" download>⬇ ${esc(n)}</a>`).join("")}
        ${j.status === "running" || j.status === "queued" ? `<button class="danger" data-act="cancel" data-id="${j.id}">Cancel</button>` : ""}
        ${["failed", "cancelled", "succeeded"].includes(j.status) ? `<button class="secondary" data-act="retry" data-id="${j.id}">Retry</button>` : ""}
        ${j.status !== "running" && j.status !== "queued" ? `<button class="danger" data-act="delete" data-id="${j.id}">Delete</button>` : ""}
      </div>
    </article>`).join("");
}

async function loadJobs() {
  try {
    const { jobs } = await (await fetch("/api/jobs")).json();
    renderJobs(jobs);
    return jobs;
  } catch { return []; }
}

$("#jobs").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]"); if (!btn) return;
  const { act, id } = btn.dataset;
  await fetch(`/api/jobs/${id}/${act === "delete" ? "" : act}`, { method: act === "delete" ? "DELETE" : "POST", headers: headers() });
  loadJobs();
});
$("#refresh-btn").addEventListener("click", loadJobs);

// ---- Deepy (our agent) -----------------------------------------------------
let deepySessionId = null;

async function loadDeepyStatus() {
  try {
    const h = await (await fetch("/api/health")).json();
    const d = h.deepy || {};
    $("#deepy-status").textContent = d.planner?.startsWith("llm")
      ? `planner: LLM (${d.model})` : "planner: local rules (set DEEPY_LLM_MODEL for an LLM brain)";
    if (d.tools) $("#deepy-tools").textContent = d.tools.join(", ");
  } catch {}
}

function deepyContextFromForm() {
  const ctx = {};
  const model = $("#model_type").value.trim(); if (model) ctx.model_type = model;
  ctx.resolution = $("#resolution").value;
  ctx.video_length = Number($("#video_length").value || 81);
  ctx.num_inference_steps = Number($("#num_inference_steps").value || 30);
  ctx.seed = Number($("#seed").value || -1);
  return ctx;
}

function renderDeepyMessages(messages) {
  const box = $("#deepy-chat");
  if (!messages?.length) { box.innerHTML = `<p class="empty">No messages yet — say hello, or try a quick action.</p>`; return; }
  box.innerHTML = messages.map((m) => {
    const steps = (m.steps || []).map((s) => {
      const detail = s.shots ? esc(JSON.stringify(s.shots, null, 1))
        : s.settings ? esc(JSON.stringify(s.settings, null, 1))
        : esc(s.summary || "");
      const job = s.job_id ? ` · job <code>${esc(s.job_id.slice(0, 8))}…</code>` : "";
      return `<details><summary>🛠️ ${esc(s.tool)} — ${esc(s.status)}${job}</summary><pre>${detail}</pre></details>`;
    }).join("");
    const att = m.attachments?.length ? `<br><span class="hint">📎 ${m.attachments.map(esc).join(", ")}</span>` : "";
    return `<div class="msg ${esc(m.role)}"><span class="who">${m.role === "user" ? "You" : "🤖 Deepy"}</span>${esc(m.content)}${att}${steps}</div>`;
  }).join("");
  box.scrollTop = box.scrollHeight;
}

async function loadDeepySessions(keepCurrent = true) {
  try {
    const { sessions } = await (await fetch("/api/deepy/sessions")).json();
    const sel = $("#deepy-session");
    sel.innerHTML = sessions.length
      ? sessions.map((s) => `<option value="${s.id}">${esc(s.title || "Untitled chat")} (${s.message_count})</option>`).join("")
      : `<option value="">(no chats yet)</option>`;
    if (!keepCurrent || !sessions.some((s) => s.id === deepySessionId)) deepySessionId = sessions[0]?.id || null;
    if (deepySessionId) sel.value = deepySessionId;
    await loadDeepyMessages();
  } catch {}
}

async function loadDeepyMessages() {
  if (!deepySessionId) { renderDeepyMessages([]); return; }
  try {
    const s = await (await fetch(`/api/deepy/sessions/${deepySessionId}`)).json();
    renderDeepyMessages(s.messages);
  } catch {}
}

async function newDeepySession() {
  const res = await fetch("/api/deepy/sessions", { method: "POST", headers: { ...headers(), "Content-Type": "application/json" }, body: "{}" });
  if (!res.ok) throw new Error("Could not create a chat (check API key).");
  const s = await res.json();
  deepySessionId = s.id;
  await loadDeepySessions(false);
}

$("#deepy-new").addEventListener("click", async () => { try { await newDeepySession(); } catch (e) { $("#deepy-error").textContent = e.message; } });
$("#deepy-delete").addEventListener("click", async () => {
  if (!deepySessionId) return;
  await fetch(`/api/deepy/sessions/${deepySessionId}`, { method: "DELETE", headers: headers() });
  deepySessionId = null; await loadDeepySessions(false);
});
$("#deepy-session").addEventListener("change", (e) => { deepySessionId = e.target.value || null; loadDeepyMessages(); });
$("#deepy-files").addEventListener("change", () => {
  $("#deepy-attach-name").textContent = [...$("#deepy-files").files].map((f) => `📎 ${f.name}`).join("  ");
});
document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => {
  $("#deepy-message").value = c.dataset.q; $("#deepy-message").focus();
}));

$("#deepy-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const err = $("#deepy-error"); err.textContent = "";
  const message = $("#deepy-message").value.trim();
  if (!message && !$("#deepy-files").files.length) { err.textContent = "Type a message or attach a file first."; return; }
  $("#deepy-send").disabled = true;
  try {
    if (!deepySessionId) await newDeepySession();
    const fd = new FormData();
    fd.set("message", message);
    fd.set("context", JSON.stringify(deepyContextFromForm()));
    [...$("#deepy-files").files].forEach((f) => fd.append("files", f));
    const res = await fetch(`/api/deepy/sessions/${deepySessionId}/messages`, { method: "POST", body: fd, headers: headers() });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Deepy failed (${res.status})`);
    $("#deepy-message").value = ""; $("#deepy-files").value = ""; $("#deepy-attach-name").textContent = "";
    await loadDeepySessions(); await loadJobs();
  } catch (e) { err.textContent = e.message; }
  finally { $("#deepy-send").disabled = false; }
});
loadHealth(); loadModels(); loadJobs(); loadDeepyStatus(); loadDeepySessions(false);
setInterval(async () => { const jobs = await loadJobs(); if (jobs.some((j) => j.status === "running" || j.status === "queued")) loadHealth(); }, 2000);
