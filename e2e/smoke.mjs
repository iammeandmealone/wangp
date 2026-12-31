// Browser smoke tests for a RUNNING Antwan Studio (start it with ./run.sh first).
//   cd e2e && npm install && npm test
//   BASE_URL=http://localhost:8000 JOBS=1 npm test   # also submits a text-to-video job (needs a working pipeline, e.g. a Colab GPU bridge)
//   BASE_URL=http://localhost:8000 FULL=1 npm test   # JOBS plus image-to-video and recreate jobs (slow)
//   CHROMIUM_LIB_DIR=/path/with/libnss3  (only if Chromium reports missing shared libraries)
// Checks: every page loads at phone width with no page errors or 5xx; the Create
// form submits a text-to-video job; with FULL=1 also an image upload job and a
// recreate job with a reference video (the upload fields must reach the job).
import { deflateSync } from "node:zlib";
import { writeFileSync, mkdtempSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import chromium from "@sparticuz/chromium";
import puppeteer from "puppeteer-core";

// Optional: a folder with the shared libraries headless Chromium needs (e.g. libnss3),
// for machines where they are not installed system-wide.
if (process.env.CHROMIUM_LIB_DIR) {
  process.env.LD_LIBRARY_PATH = [process.env.CHROMIUM_LIB_DIR, process.env.LD_LIBRARY_PATH].filter(Boolean).join(":");
}
const BASE = (process.env.BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const FULL = process.env.FULL === "1";
// Job checks need a configured generation pipeline (Colab GPU bridge). Without one the
// Create form won't submit, so they are skipped unless asked for.
const JOBS = FULL || process.env.JOBS === "1";
const VIDEO = process.env.VIDEO_FIXTURE || ""; // optional mp4 for the recreate check
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
const check = (name, ok, detail = "") => {
  results.push({ name, ok, detail });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? "  — " + detail : ""}`);
};

async function getJobs() {
  const r = await fetch(`${BASE}/api/jobs?limit=200`);
  const d = await r.json();
  return Array.isArray(d) ? d : d.jobs || [];
}
async function waitForNewJob(before, marker, ms = 240000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const fresh = (await getJobs()).filter((j) => !before.has(j.id) && (j.prompt || "").includes(marker));
    const done = fresh.find((j) => ["succeeded", "failed", "cancelled"].includes(j.status));
    if (done) return done;
    await wait(2000);
  }
  return null;
}
function makePng(path) {
  // 64x64 solid blue PNG, written by hand so no image tools are needed.
  const crc = (buf) => { let c, t = [];
    for (let n = 0; n < 256; n++) { c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; }
    let x = 0xffffffff; for (const b of buf) x = t[(x ^ b) & 0xff] ^ (x >>> 8); return (x ^ 0xffffffff) >>> 0; };
  const chunk = (type, data) => { const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const td = Buffer.concat([Buffer.from(type), data]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(td));
    return Buffer.concat([len, td, c]); };
  const w = 64, h = 64; const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 2;
  const raw = Buffer.alloc((w * 3 + 1) * h);
  for (let y = 0; y < h; y++) { raw[y * (w * 3 + 1)] = 0; for (let x = 0; x < w; x++) { const o = y * (w * 3 + 1) + 1 + x * 3; raw[o] = 40; raw[o + 1] = 120; raw[o + 2] = 220; } }
  writeFileSync(path, Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]));
}

const dir = mkdtempSync(join(tmpdir(), "antwan-e2e-"));
const png = join(dir, "still.png");
makePng(png);

const browser = await puppeteer.launch({ executablePath: await chromium.executablePath(), args: chromium.args, headless: true });
const page = await browser.newPage();
await page.setViewport({ width: 390, height: 844, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
const pageErrors = [];
page.on("pageerror", (e) => pageErrors.push(e.message));
page.on("response", (r) => { if (r.status() >= 500) pageErrors.push(`HTTP ${r.status()} ${r.url()}`); });

try {
  // 1) every page loads, no errors, no horizontal overflow
  for (const p of ["/oris", "/create", "/jobs", "/gallery", "/flow", "/setup"]) {
    pageErrors.length = 0;
    await page.goto(BASE + p, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(".studio-shell", { timeout: 30000 }).catch(() => {});
    await wait(800);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    check(`page ${p} loads`, pageErrors.length === 0 && !overflow, pageErrors.join("; ") || (overflow ? "horizontal overflow" : ""));
  }

  // 2) text-to-video from the Create form
  await page.goto(BASE + "/create", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("textarea", { timeout: 30000 });
  if (!JOBS) {
    console.log("SKIP  create: job checks (set JOBS=1 with a working pipeline, e.g. Colab GPU)");
  } else {
  const marker = "smoke text " + Date.now();
  const before = new Set((await getJobs()).map((j) => j.id));
  await page.type("textarea", marker);
  await page.evaluate(() => [...document.querySelectorAll("button.ant-btn-primary")].find((b) => !b.disabled && !/validate/i.test(b.textContent))?.click());
  const t2v = await waitForNewJob(before, marker);
  check("create: text to video job succeeds", t2v?.status === "succeeded", t2v ? `${t2v.status} ${t2v.error || ""}`.trim() : "no job seen");
  }

  if (FULL) {
    // 3) image-to-video with an uploaded still: the upload must reach the job
    await page.goto(BASE + "/create", { waitUntil: "domcontentloaded" });
    await page.waitForSelector("textarea", { timeout: 30000 });
    await page.evaluate(() => [...document.querySelectorAll(".ant-segmented-item-label")].find((l) => /image/i.test(l.textContent))?.click());
    await wait(800);
    const img = await page.$('input[type="file"][accept^="image"]');
    if (img) await img.uploadFile(png);
    await wait(1000);
    const m3 = "smoke still " + Date.now();
    const b3 = new Set((await getJobs()).map((j) => j.id));
    await page.type("textarea", m3);
    await page.evaluate(() => [...document.querySelectorAll("button.ant-btn-primary")].find((b) => !b.disabled && !/validate/i.test(b.textContent))?.click());
    const j3 = await waitForNewJob(b3, m3);
    check("create: image to video uses the uploaded still", j3?.status === "succeeded" && j3.input_names?.includes("still.png"),
      j3 ? `${j3.status} inputs=${JSON.stringify(j3.input_names)}` : "no job seen");

    // 4) recreate with a reference video
    if (VIDEO && existsSync(VIDEO)) {
      await page.goto(BASE + "/create", { waitUntil: "domcontentloaded" });
      await page.waitForSelector("textarea", { timeout: 30000 });
      await page.evaluate(() => [...document.querySelectorAll(".ant-segmented-item-label")].find((l) => /recreate/i.test(l.textContent))?.click());
      await wait(800);
      const vid = await page.$('input[type="file"][accept^="video"]');
      if (vid) await vid.uploadFile(VIDEO);
      await wait(1000);
      const m4 = "smoke recreate " + Date.now();
      const b4 = new Set((await getJobs()).map((j) => j.id));
      await page.type("textarea", m4);
      await page.evaluate(() => [...document.querySelectorAll("button.ant-btn-primary")].find((b) => !b.disabled && !/validate/i.test(b.textContent))?.click());
      const j4 = await waitForNewJob(b4, m4);
      check("create: recreate uses the reference video", j4?.status === "succeeded" && (j4.input_names || []).length > 0,
        j4 ? `${j4.status} inputs=${JSON.stringify(j4.input_names)}` : "no job seen");
    } else {
      console.log("SKIP  recreate: set VIDEO_FIXTURE to an mp4 to run it");
    }
  }

  // 5) view state survives navigation: Oris draft + Jobs search filter
  const clickNav = async (label) => {
    await page.evaluate((label) => {
      const btn = [...document.querySelectorAll(".studio-nav-item, .mobile-tabbar button")]
        .find((b) => (b.textContent || "").trim().startsWith(label));
      btn?.click();
    }, label);
    await wait(700);
  };
  const draftMarker = "draft " + Date.now();
  await page.goto(BASE + "/oris", { waitUntil: "domcontentloaded" });
  await page.waitForSelector('input[placeholder*="Ask Oris"]', { timeout: 30000 });
  await page.type('input[placeholder*="Ask Oris"]', draftMarker);
  await clickNav("Jobs");
  await clickNav("Oris");
  const draftBack = await page.evaluate(() => document.querySelector('input[placeholder*="Ask Oris"]')?.value || "");
  check("state: Oris draft survives navigation", draftBack.includes(draftMarker), draftBack);

  const filterMarker = "filter" + Date.now();
  await page.goto(BASE + "/jobs", { waitUntil: "domcontentloaded" });
  await page.waitForSelector('input[aria-label="Search prompts"]', { timeout: 30000 });
  await page.type('input[aria-label="Search prompts"]', filterMarker);
  await clickNav("Gallery");
  await clickNav("Jobs");
  const filterBack = await page.evaluate(() => document.querySelector('input[aria-label="Search prompts"]')?.value || "");
  check("state: Jobs search survives navigation", filterBack === filterMarker, filterBack);

  // 6) invalid custom settings JSON is caught in the browser: inline error on
  // the field, and Create submits nothing (no 422 round-trip, no queued job).
  // The custom settings field lives in the Advanced collapse panel, which
  // mounts its content only once expanded — open the panel first, then fill
  // by the field's unique placeholder.
  await page.goto(BASE + "/create", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("textarea", { timeout: 30000 });
  const badMarker = "smoke badjson " + Date.now();
  const badBefore = new Set((await getJobs()).map((j) => j.id));
  await page.type("textarea", badMarker);
  await page.evaluate(() => {
    const header = [...document.querySelectorAll(".ant-collapse-header")]
      .find((h) => /advanced/i.test(h.textContent || ""));
    header?.click();
  });
  await page.waitForSelector('textarea[placeholder*="denoising"]', { timeout: 10000 }).catch(() => {});
  await wait(400);
  const filled = await page.evaluate(() => {
    const ta = document.querySelector('textarea[placeholder*="denoising"]');
    if (!ta) return false;
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value").set;
    setter.call(ta, "{not json");
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    return true;
  });
  await wait(600);
  const inlineError = await page.evaluate(() =>
    [...document.querySelectorAll(".ant-form-item")].some((i) =>
      i.classList.contains("ant-form-item-has-error") && /not valid JSON/i.test(i.textContent || "")));
  await page.evaluate(() => [...document.querySelectorAll("button.ant-btn-primary")].find((b) => !b.disabled && !/validate/i.test(b.textContent))?.click());
  await wait(2500);
  const created = (await getJobs()).some((j) => !badBefore.has(j.id) && (j.prompt || "").includes(badMarker));
  check("create: invalid settings JSON blocks submit with inline error", filled && inlineError && !created,
    `filled=${filled} inlineError=${inlineError} created=${created}`);
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
