"use strict";
// OptiKoi browser UI. Camera source is chosen on the page:
//   laptop -> browser webcam (getUserMedia), frame uploaded to /api/analyze
//   pi     -> server fetches <pi address>/capture; preview uses <pi address>/stream
//   upload -> image file

const $ = (s) => document.querySelector(s);
const el = {
  status: $("#status"), source: $("#source"), device: $("#device"), deviceWrap: $("#device-wrap"),
  piWrap: $("#pi-wrap"), piUrl: $("#pi-url"), uploadWrap: $("#upload-wrap"), file: $("#file"),
  video: $("#video"), piPreview: $("#pi-preview"), uploadPreview: $("#upload-preview"),
  previewMsg: $("#preview-msg"), capture: $("#capture"), canvas: $("#canvas"),
  resultEmpty: $("#result-empty"), result: $("#result"), resultId: $("#result-id"),
  oVariety: $("#o-variety"), oGrade: $("#o-grade"), oNote: $("#o-note"), oReset: $("#o-reset"),
  hBody: $("#h-body"), hSummary: $("#h-summary"),
};

let META = null;
let stream = null;
let current = null;      // history record shown in the result panel
let view = "overlay";    // overlay | original
let busy = false;

// ------------------------------------------------------------------ helpers
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = (x) => (x == null ? "-" : `${Math.round(x * 100)}%`);
const fx = (x, d = 2) => (x == null ? "-" : Number(x).toFixed(d));
const vlabel = (v) => (v ? (META.varieties.find((x) => x.value === v)?.label ?? v) : "-");

async function api(url, opts = {}) {
  const r = await fetch(url, opts);
  const j = await r.json().catch(() => ({ error: r.statusText }));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

function setStatus(text, kind = "") {
  el.status.textContent = text;
  el.status.className = `pill ${kind}`;
}

function gradeClass(g) {
  return { A: "g-A", B: "g-B", Cull: "g-Cull" }[g] || "g-other";
}

function previewMsg(text) {
  el.previewMsg.textContent = text || "";
  el.previewMsg.hidden = !text;
}

// ------------------------------------------------------------------- camera
function stopStream() {
  if (stream) stream.getTracks().forEach((t) => t.stop());
  stream = null;
  el.video.srcObject = null;
}

async function listDevices() {
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
  const active = stream?.getVideoTracks()[0]?.getSettings().deviceId;
  el.device.innerHTML = devs
    .map((d, i) => `<option value="${esc(d.deviceId)}">${esc(d.label || `Camera ${i + 1}`)}</option>`)
    .join("");
  if (active) el.device.value = active;
}

async function startLaptop(deviceId) {
  stopStream();
  previewMsg("");
  if (!navigator.mediaDevices?.getUserMedia) {
    previewMsg("Camera not available. Open the page at http://localhost:5000 (browsers block cameras on plain http addresses).");
    return;
  }
  const video = { width: { ideal: 1920 }, height: { ideal: 1080 } };
  if (deviceId) video.deviceId = { exact: deviceId };
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video, audio: false });
  } catch (e) {
    if (deviceId) return startLaptop(null); // saved camera gone -> default camera
    previewMsg(`Camera unavailable: ${e.message}`);
    return;
  }
  el.video.srcObject = stream;
  await listDevices();
}

function startPi() {
  const url = el.piUrl.value.trim().replace(/\/+$/, "");
  previewMsg("");
  if (!url) {
    el.piPreview.hidden = true;
    previewMsg("Enter the Raspberry Pi address, e.g. http://raspberrypi.local:8000");
    return;
  }
  el.piPreview.hidden = false;
  el.piPreview.onerror = () => previewMsg(`No preview from ${url}/stream - is pi_camera_server.py running?`);
  el.piPreview.onload = () => previewMsg("");
  el.piPreview.src = `${url}/stream`;
}

async function setSource(src) {
  localStorage.setItem("optikoi.source", src);
  el.source.value = src;
  el.deviceWrap.hidden = src !== "laptop";
  el.piWrap.hidden = src !== "pi";
  el.uploadWrap.hidden = src !== "upload";
  el.video.hidden = src !== "laptop";
  el.piPreview.hidden = src !== "pi";
  el.uploadPreview.hidden = src !== "upload" || !el.uploadPreview.src;
  previewMsg("");
  if (src !== "laptop") stopStream();
  if (src !== "pi") el.piPreview.removeAttribute("src");   // stop the MJPEG stream
  if (src === "laptop") await startLaptop(localStorage.getItem("optikoi.device"));
  if (src === "pi") startPi();
  if (src === "upload" && !el.file.files[0]) previewMsg("Choose an image file.");
}

function grabLaptopFrame() {
  const v = el.video;
  if (!stream || !v.videoWidth) throw new Error("The camera is not ready yet");
  el.canvas.width = v.videoWidth;
  el.canvas.height = v.videoHeight;
  el.canvas.getContext("2d").drawImage(v, 0, 0);
  return new Promise((res) => el.canvas.toBlob(res, "image/jpeg", 0.95));
}

async function capture() {
  if (busy) return;
  busy = true;
  el.capture.disabled = true;
  setStatus("Analysing...", "busy");
  try {
    const fd = new FormData();
    const src = el.source.value;
    fd.append("source", src);
    if (src === "laptop") {
      fd.append("image", await grabLaptopFrame(), "capture.jpg");
    } else if (src === "pi") {
      if (!el.piUrl.value.trim()) throw new Error("Enter the Raspberry Pi address first");
      fd.append("pi_url", el.piUrl.value.trim());
    } else {
      const f = el.file.files[0];
      if (!f) throw new Error("Choose an image file first");
      fd.append("image", f, f.name);
    }
    const rec = await api("/api/analyze", { method: "POST", body: fd });
    view = "overlay";
    showResult(rec);
    await loadHistory();
    setStatus("Ready", "ok");
  } catch (e) {
    setStatus(e.message, "err");
  } finally {
    busy = false;
    el.capture.disabled = false;
  }
}

// ------------------------------------------------------------------- result
function bar(id, value) {
  $(id).style.width = `${Math.max(0, Math.min(1, value ?? 0)) * 100}%`;
}

function showResult(rec) {
  current = rec;
  const d = rec.ovr_detail || rec.detail;   // the grading currently in force
  el.resultEmpty.hidden = true;
  el.result.hidden = false;
  el.resultId.textContent = `#${rec.id} - ${rec.ts.replace("T", " ")}`;

  // variety
  $("#r-variety").textContent = vlabel(rec.final_variety);
  $("#r-variety-sub").textContent = rec.ovr_variety
    ? `Manually changed (system: ${vlabel(rec.pred_variety)}, ${pct(rec.variety_conf)})`
    : rec.pred_variety ? `Confidence ${pct(rec.variety_conf)}` : "No fish / variety detected";

  // grade
  const g = $("#r-grade");
  g.textContent = rec.final_grade || "-";
  g.className = `grade ${gradeClass(rec.final_grade)}`;
  $("#r-grade-sub").textContent = rec.ovr_grade
    ? `Manually changed (system: ${rec.system_grade})`
    : rec.ovr_variety ? `Re-graded as ${vlabel(rec.ovr_variety)}` : "";

  // alerts: re-capture reasons + triggered cull rules
  const alerts = [];
  if (rec.system_grade === "RECAPTURE")
    alerts.push(`<div class="alert warn"><b>Re-capture needed:</b> ${esc(d.issues.join("; ") || "no fish detected")}</div>`);
  if (d.status && d.status !== "ok")
    alerts.push(`<div class="alert warn">${esc(d.status)}</div>`);
  d.gates.forEach((x) => alerts.push(`<div class="alert bad"><b>Cull rule:</b> ${esc(x)}</div>`));
  if (rec.ovr_note) alerts.push(`<div class="alert info"><b>Override note:</b> ${esc(rec.ovr_note)}</div>`);
  $("#r-alerts").innerHTML = alerts.join("");

  // scores
  bar("#b-total", d.total); bar("#b-pattern", d.pattern); bar("#b-prop", d.proportion_score);
  $("#v-total").textContent = fx(d.total);
  $("#v-pattern").textContent = fx(d.pattern);
  $("#v-prop").textContent = fx(d.proportion_score);
  const [lo, hi] = META.ratio_range;
  $("#r-ratio").textContent = d.ratio == null ? "Head : length ratio not measured"
    : `Head : whole length (to tail base) = 1 : ${fx(d.ratio)}   (target 1 : ${lo} - ${hi})`;

  // image
  updateImage();

  // breakdown
  $("#r-components").innerHTML = d.components.length
    ? d.components.map((c) => `<tr title="${esc(c.note)}"><td>${esc(c.id)}</td><td>${esc(c.what)}</td>
        <td>${fx(c.value, 3)}</td><td><div class="mini"><div style="width:${c.score * 100}%"></div></div>${fx(c.score)}</td>
        <td>${fx(c.weight)}</td></tr>`).join("")
    : `<tr><td colspan="5" class="muted">No score (fish was not graded)</td></tr>`;

  // override form
  el.oVariety.value = rec.ovr_variety || "";
  el.oGrade.value = rec.ovr_grade || "";
  el.oNote.value = rec.ovr_note || "";
  el.oReset.hidden = !rec.overridden;
  el.oVariety.options[0].textContent = `Keep system (${vlabel(rec.pred_variety)})`;
  el.oGrade.options[0].textContent = "Keep system grade";

  document.querySelectorAll("#history-card tr[data-id]").forEach((tr) =>
    tr.classList.toggle("sel", Number(tr.dataset.id) === rec.id));
}

function updateImage() {
  if (!current) return;
  const overlay = current.ovr_overlay_url || current.overlay_url;
  $("#r-image").src = view === "overlay" ? overlay : current.image_url;
  document.querySelectorAll(".toggle button").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
}

async function saveOverride(ev) {
  ev.preventDefault();
  if (!current) return;
  setStatus("Saving override...", "busy");
  try {
    const rec = await api(`/api/history/${current.id}/override`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ variety: el.oVariety.value, grade: el.oGrade.value, note: el.oNote.value }),
    });
    showResult(rec);
    await loadHistory();
    setStatus("Override saved", "ok");
  } catch (e) {
    setStatus(e.message, "err");
  }
}

async function resetOverride() {
  if (!current) return;
  try {
    const rec = await api(`/api/history/${current.id}/override`, { method: "DELETE" });
    showResult(rec);
    await loadHistory();
    setStatus("Override removed", "ok");
  } catch (e) {
    setStatus(e.message, "err");
  }
}

// ------------------------------------------------------------------ history
async function loadHistory() {
  const rows = await api("/api/history?limit=500");
  const n = { A: 0, B: 0, Cull: 0, other: 0 };
  rows.forEach((r) => (r.final_grade in n ? n[r.final_grade]++ : n.other++));
  el.hSummary.innerHTML = `${rows.length} fish &nbsp; <span class="tag g-A">A ${n.A}</span>
    <span class="tag g-B">B ${n.B}</span> <span class="tag g-Cull">Cull ${n.Cull}</span>
    <span class="tag g-other">Re-capture ${n.other}</span> &nbsp; overridden ${rows.filter((r) => r.overridden).length}`;

  el.hBody.innerHTML = rows.map((r) => {
    const variety = r.ovr_variety
      ? `${esc(vlabel(r.final_variety))} <s class="muted">${esc(vlabel(r.pred_variety))}</s>`
      : esc(vlabel(r.final_variety));
    const grade = `<span class="tag ${gradeClass(r.final_grade)}">${esc(r.final_grade)}</span>` +
      (r.ovr_grade ? ` <s class="muted">${esc(r.system_grade)}</s>` : "");
    const det = r.ovr_detail || r.detail;
    return `<tr data-id="${r.id}" class="${current && current.id === r.id ? "sel" : ""}">
      <td><img class="thumb" src="${esc(r.image_url)}" alt="" loading="lazy"></td>
      <td>${r.id}${cloudMark(r)}</td><td>${esc(r.ts.replace("T", " "))}</td><td>${esc(r.source)}</td>
      <td>${variety}</td><td>${grade}</td><td>${fx(det.total)}</td>
      <td>${r.overridden ? `<span title="${esc(r.ovr_note || "")}">&#9998; manual</span>` : ""}</td>
      <td><button class="link del" data-del="${r.id}" title="Delete">&#10005;</button></td></tr>`;
  }).join("") || `<tr><td colspan="9" class="muted">No fish analysed yet.</td></tr>`;
}

async function onHistoryClick(ev) {
  const del = ev.target.closest("[data-del]");
  if (del) {
    ev.stopPropagation();
    const id = Number(del.dataset.del);
    if (!confirm(`Delete history item #${id}?`)) return;
    await api(`/api/history/${id}`, { method: "DELETE" });
    if (current && current.id === id) {
      current = null;
      el.result.hidden = true;
      el.resultEmpty.hidden = false;
      el.resultId.textContent = "";
    }
    await loadHistory();
    return;
  }
  const tr = ev.target.closest("tr[data-id]");
  if (!tr) return;
  view = "overlay";
  showResult(await api(`/api/history/${tr.dataset.id}`));
  window.scrollTo({ top: 0, behavior: "smooth" });
}

// -------------------------------------------------------------------- cloud
const cloudBtn = $("#cloud");
let cloudPending = null;

async function refreshCloud() {
  let s;
  try { s = await api("/api/sync"); } catch { return; }
  if (!s.enabled) { cloudBtn.hidden = true; return; }
  cloudBtn.hidden = false;
  if (s.last_error) {
    cloudBtn.textContent = `Cloud: offline, ${s.pending} waiting`;
    cloudBtn.className = "pill err";
    cloudBtn.title = `${s.last_error}\nRetrying automatically. Click to retry now.`;
  } else if (s.pending) {
    cloudBtn.textContent = `Cloud: uploading ${s.pending}...`;
    cloudBtn.className = "pill busy";
    cloudBtn.title = "Click to upload now";
  } else {
    cloudBtn.textContent = "Cloud: up to date";
    cloudBtn.className = "pill ok";
    cloudBtn.title = `${s.url} (device ${s.device_id})${s.last_ok ? `\nLast upload ${s.last_ok}` : ""}`;
  }
  if (cloudPending !== null && cloudPending !== s.pending) loadHistory().catch(() => {});
  cloudPending = s.pending;
}

function cloudMark(r) {
  if (!r.cloud) return "";
  return r.cloud === "synced"
    ? `<span class="cloud-mark synced" title="Uploaded to the server">&#9729;</span>`
    : `<span class="cloud-mark pending" title="Waiting to upload">&#8987;</span>`;
}

// --------------------------------------------------------------------- init
async function init() {
  try {
    META = await api("/api/meta");
  } catch (e) {
    setStatus(`Server not reachable: ${e.message}`, "err");
    return;
  }
  el.oVariety.innerHTML = `<option value="">Keep system</option>` +
    META.varieties.map((v) => `<option value="${esc(v.value)}">${esc(v.label)}</option>`).join("");
  el.oGrade.innerHTML = `<option value="">Keep system grade</option>` +
    META.grades.map((g) => `<option value="${g}">${g}</option>`).join("");
  $("#m-A").style.left = `${META.thresholds.A * 100}%`;
  $("#m-B").style.left = `${META.thresholds.B * 100}%`;
  $("#m-A").title = `A from ${META.thresholds.A}`;
  $("#m-B").title = `B from ${META.thresholds.B}`;

  el.piUrl.value = localStorage.getItem("optikoi.piUrl") || "";
  el.source.addEventListener("change", () => setSource(el.source.value));
  el.device.addEventListener("change", () => {
    localStorage.setItem("optikoi.device", el.device.value);
    startLaptop(el.device.value);
  });
  el.piUrl.addEventListener("change", () => {
    localStorage.setItem("optikoi.piUrl", el.piUrl.value.trim());
    startPi();
  });
  el.file.addEventListener("change", () => {
    const f = el.file.files[0];
    if (!f) return;
    el.uploadPreview.src = URL.createObjectURL(f);
    el.uploadPreview.hidden = false;
    previewMsg("");
  });
  el.capture.addEventListener("click", capture);
  document.addEventListener("keydown", (e) => {
    if (e.code !== "Space" || e.repeat) return;
    if (e.target.closest("input, select, textarea, button, summary")) return;
    e.preventDefault();
    capture();
  });
  document.querySelectorAll(".toggle button").forEach((b) =>
    b.addEventListener("click", () => { view = b.dataset.view; updateImage(); }));
  $("#override").addEventListener("submit", saveOverride);
  el.oReset.addEventListener("click", resetOverride);
  el.hBody.addEventListener("click", onHistoryClick);

  await loadHistory().catch((e) => setStatus(`History: ${e.message}`, "err"));
  setStatus("Ready", "ok");
  cloudBtn.addEventListener("click", async () => {
    try { await api("/api/sync", { method: "POST" }); } catch (e) { setStatus(e.message, "err"); }
    setTimeout(refreshCloud, 1500);
  });
  refreshCloud();
  setInterval(refreshCloud, 4000);
  const linked = location.hash.match(/^#(\d+)$/);   // e.g. http://localhost:5000/#12 opens item 12
  if (linked) api(`/api/history/${linked[1]}`).then(showResult).catch(() => {});
  // not awaited: the camera permission prompt must not block the rest of the page
  setSource(localStorage.getItem("optikoi.source") || "laptop");
}

init();
