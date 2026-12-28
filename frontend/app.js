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

loadHealth(); loadModels(); loadJobs();
setInterval(async () => { const jobs = await loadJobs(); if (jobs.some((j) => j.status === "running" || j.status === "queued")) loadHealth(); }, 2000);
