// Audiobook Maker web interface. Vanilla JS, no dependencies.
// The page never builds HTML from strings: everything goes through
// createElement/textContent, which keeps it compatible with Trusted Types.
"use strict";

const $ = (id) => document.getElementById(id);
const SETTINGS_KEY = "audiobook-maker-settings";
const THEME_KEY = "color-scheme";
const STATUS_TEXT = {
  analysing: "Reading the book",
  ready: "Ready to convert",
  queued: "Waiting in the queue",
  running: "Converting",
  cancelling: "Cancelling",
  cancelled: "Cancelled",
  done: "Finished",
  failed: "Failed",
};
const ACTIVE = ["analysing", "queued", "running", "cancelling"];

let config = null;
let currentJob = null;
let pollTimer = 0;
let lastAnnouncedStatus = "";
const MAX_LOG_LINES = 2000;
let logLines = [];
let logEnd = 0;
let previewAudio = null;

// ----- small helpers -------------------------------------------------------

function storageGet(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function storageSet(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // Storage may be unavailable; settings simply are not remembered.
  }
}

function announce(message) {
  const region = $("announcer");
  region.textContent = "";
  // A fresh text node after clearing makes repeated messages re-announce.
  window.setTimeout(() => { region.textContent = message; }, 50);
}

function showAlert(message) {
  $("alert").textContent = message || "";
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function formatDuration(minutes) {
  const total = Math.max(1, Math.round(minutes));
  const hours = Math.floor(total / 60);
  const mins = total % 60;
  const parts = [];
  if (hours) parts.push(`${hours} hour${hours === 1 ? "" : "s"}`);
  if (mins || !hours) parts.push(`${mins} minute${mins === 1 ? "" : "s"}`);
  return parts.join(" ");
}

function formatSize(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

async function requestJson(url, options) {
  const response = await fetch(url, options);
  let payload = {};
  try {
    payload = await response.json();
  } catch {
    // Non-JSON error bodies fall through to the generic message.
  }
  if (!response.ok) {
    throw new Error(payload.error || `The server returned an error (${response.status}).`);
  }
  return payload;
}

// ----- validation (only after interaction, per :user-invalid) -------------

const supportsUserInvalid = CSS.supports("selector(:user-invalid)");
const touched = new WeakSet();

function isUserInvalid(field) {
  return field.matches(":is(:user-invalid, .user-invalid-fallback)");
}

function syncAria(field) {
  if (!supportsUserInvalid) {
    field.classList.toggle("user-invalid-fallback", touched.has(field) && !field.validity.valid);
  }
  const invalid = isUserInvalid(field);
  field.setAttribute("aria-invalid", String(invalid));
  const errorId = field.dataset.error;
  const ids = (field.getAttribute("aria-describedby") || "")
    .split(/\s+/)
    .filter((id) => id && id !== errorId);
  if (invalid) ids.push(errorId);
  field.setAttribute("aria-describedby", ids.join(" "));
}

function setupValidation(field) {
  const errorText = $(`${field.dataset.error}-text`);
  let blurTimer = 0;
  const mark = () => touched.add(field);
  field.addEventListener("blur", () => {
    mark();
    syncAria(field);
    window.clearTimeout(blurTimer);
    blurTimer = window.setTimeout(() => {
      if (isUserInvalid(field)) announce(errorText.textContent);
    }, 500);
  });
  field.addEventListener("change", () => { mark(); syncAria(field); });
  field.addEventListener("input", () => syncAria(field));
  field.addEventListener("invalid", () => { mark(); syncAria(field); });
}

// ----- configuration and remembered settings --------------------------------

function selectedValue(name) {
  const checked = document.querySelector(`input[name="${name}"]:checked`);
  return checked ? checked.value : "";
}

function checkValue(name, value) {
  const input = document.querySelector(`input[name="${name}"][value="${CSS.escape(String(value))}"]`);
  if (input) input.checked = true;
}

function readSettings() {
  return {
    voice: $("voice").value,
    rate: Number($("rate").value),
    bitrate: Number(selectedValue("bitrate")),
    output: selectedValue("output"),
    workers: $("workers").value === "" ? null : Number($("workers").value),
  };
}

function saveSettings() {
  storageSet(SETTINGS_KEY, JSON.stringify(readSettings()));
}

function restoreSettings() {
  let saved = {};
  try {
    saved = JSON.parse(storageGet(SETTINGS_KEY) || "{}") || {};
  } catch {
    saved = {};
  }
  if (saved.voice && config.voices.some((voice) => voice.id === saved.voice)) {
    $("voice").value = saved.voice;
  }
  if (Number.isInteger(saved.rate) && saved.rate >= config.rate.min && saved.rate <= config.rate.max) {
    $("rate").value = saved.rate;
  }
  if (config.bitrates.includes(saved.bitrate)) checkValue("bitrate", saved.bitrate);
  if (["mp3", "m4b", "both"].includes(saved.output)) checkValue("output", saved.output);
  if (Number.isInteger(saved.workers) && saved.workers >= 1 && saved.workers <= config.max_workers) {
    $("workers").value = saved.workers;
  }
}

function updateRate() {
  const rate = Number($("rate").value);
  const text = `${rate} words per minute`;
  $("rate-value").textContent = text;
  $("rate").setAttribute("aria-valuetext", text);
  updateEstimate();
}

function applyTheme(choice) {
  const meta = document.querySelector('meta[name="color-scheme"]');
  meta.content = choice === "light" || choice === "dark" ? choice : "light dark";
  checkValue("theme", choice === "light" || choice === "dark" ? choice : "system");
}

async function loadConfig() {
  config = await requestJson("/api/config");

  const voice = $("voice");
  for (const item of config.voices) voice.add(new Option(item.name, item.id));
  $("voice-hint").textContent =
    `${config.voices.length} ${config.engine} voice${config.voices.length === 1 ? "" : "s"} on this server.`;

  const rate = $("rate");
  rate.min = config.rate.min;
  rate.max = config.rate.max;
  rate.value = config.rate.default;
  $("rate-hint").textContent =
    `Words per minute, from ${config.rate.min} to ${config.rate.max}. The default is ${config.rate.default}.`;

  const workers = $("workers");
  workers.max = config.max_workers;
  workers.placeholder = "Automatic";
  $("workers-hint").textContent =
    `From 1 to ${config.max_workers}. Leave empty to use every processor core; use 1 for one track at a time.`;
  $("workers-error-text").textContent = `Enter a whole number from 1 to ${config.max_workers}, or leave it empty.`;

  const types = config.pdf ? "PDF, TXT, DOCX, or EPUB" : "TXT, DOCX, or EPUB";
  $("book-hint").textContent =
    `${types}, up to ${config.max_upload_mb} MB. You can also drop a file onto this box.`;
  if (!config.pdf) $("book").accept = ".txt,.docx,.epub";
  $("footer-text").textContent =
    `Audiobook Maker ${config.version} · Speech by ${config.engine} · Files are deleted after ${config.keep_hours} hours.`;

  restoreSettings();
  updateRate();
  applyTheme(storageGet(THEME_KEY));
}

// ----- step 1: choose and upload ------------------------------------------

function checkBookFile() {
  const input = $("book");
  const file = input.files[0];
  let message = "";
  if (file) {
    const extension = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
    const allowed = input.accept.split(",");
    if (!allowed.includes(extension)) {
      message = `"${file.name}" is not a supported book. Choose a ${allowed.join(", ")} file.`;
    } else if (config && file.size > config.max_upload_mb * 1024 * 1024) {
      message = `"${file.name}" is larger than ${config.max_upload_mb} MB. Choose a smaller file.`;
    }
  }
  input.setCustomValidity(message);
  $("book-error-text").textContent = message || "Choose a PDF, TXT, DOCX, or EPUB file.";
  syncAria(input);
}

function setupDropZone() {
  const zone = $("drop-zone");
  const input = $("book");
  let depth = 0;
  zone.addEventListener("dragenter", (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    depth += 1;
    zone.classList.add("is-dragging");
  });
  zone.addEventListener("dragover", (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  });
  zone.addEventListener("dragleave", () => {
    depth = Math.max(0, depth - 1);
    if (!depth) zone.classList.remove("is-dragging");
  });
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    depth = 0;
    zone.classList.remove("is-dragging");
    const file = event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    announce(`Chosen file: ${file.name}`);
    input.focus();
  });
}

async function uploadBook(event) {
  event.preventDefault();
  showAlert("");
  checkBookFile();
  const input = $("book");
  if (!input.reportValidity()) return;

  const file = input.files[0];
  const button = $("upload-button");
  button.disabled = true;
  button.textContent = "Uploading…";
  try {
    const job = await requestJson(`/api/books?filename=${encodeURIComponent(file.name)}`, {
      method: "POST",
      body: file,
    });
    history.replaceState(null, "", `#${job.id}`);
    currentJob = job;
    $("analysing").hidden = false;
    announce("Book uploaded. Reading it now.");
    poll();
  } catch (error) {
    showAlert(error.message);
    button.disabled = false;
    button.textContent = "Upload and analyse";
  }
}

// ----- step 2: review ---------------------------------------------------------

function updateEstimate() {
  const target = $("estimate");
  if (!target || !currentJob || !currentJob.analysis) return;
  const words = currentJob.analysis.words_total;
  target.textContent = `About ${formatDuration(words / Number($("rate").value))} at the chosen rate`;
}

function addSummary(list, term, value) {
  list.append(element("dt", term));
  const detail = element("dd", value);
  list.append(detail);
  return detail;
}

function renderReview(job) {
  const analysis = job.analysis;
  const summary = $("summary");
  summary.replaceChildren();
  addSummary(summary, "File", job.filename);
  addSummary(summary, "Type", analysis.source_type);
  addSummary(summary, "Words", analysis.words_total.toLocaleString());
  addSummary(
    summary,
    "Chapters",
    `${analysis.main_headings.length}, starting at “${analysis.main_start}”`,
  );
  addSummary(summary, "Length", "").id = "estimate";
  addSummary(summary, "Cover art", analysis.has_cover_art ? "Found and will be embedded" : "None found");
  updateEstimate();

  const warnings = $("warnings");
  warnings.replaceChildren(
    ...analysis.warnings.map((text) => element("p", `Warning: ${text}`, "warning")),
  );

  $("title").value = analysis.suggested_title || "";
  $("author").value = analysis.suggested_author || "";

  const list = $("front-list");
  list.replaceChildren();
  analysis.front_sections.forEach((section, index) => {
    const row = element("div", undefined, "choice");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.id = `front-${index}`;
    box.name = "front_matter";
    box.value = String(index);
    box.checked = section.assessment === "likely keep";
    const hintId = `front-${index}-hint`;
    box.setAttribute("aria-describedby", hintId);
    const text = element("div");
    const label = element("label", section.heading);
    label.htmlFor = box.id;
    const words = `${section.words} word${section.words === 1 ? "" : "s"}`;
    const assessment = section.assessment.charAt(0).toUpperCase() + section.assessment.slice(1);
    const hint = element("p", `${assessment}, ${words}. ${section.preview}`, "hint");
    hint.id = hintId;
    text.append(label, hint);
    row.append(box, text);
    list.append(row);
  });
  const hasFront = analysis.front_sections.length > 0;
  $("front-actions").hidden = !hasFront;
  if (!hasFront) list.append(element("p", "No front matter was detected.", "hint"));

  $("chapters-summary").textContent = `Detected chapters (${analysis.main_headings.length})`;
  $("chapters-list").replaceChildren(...analysis.main_headings.map((heading) => element("li", heading)));

  $("upload-step").hidden = true;
  $("analysing").hidden = true;
  $("review-step").hidden = false;
  $("review-heading").focus();
}

function setFrontMatter(checked) {
  for (const box of document.querySelectorAll('input[name="front_matter"]')) box.checked = checked;
  announce(checked ? "All front matter selected." : "All front matter cleared.");
}

// ----- step 3: start ------------------------------------------------------------

async function startConversion(event) {
  event.preventDefault();
  showAlert("");
  if (!currentJob || currentJob.status !== "ready") {
    showAlert("Upload and analyse a book before starting the conversion.");
    $("book").focus();
    return;
  }
  const settings = readSettings();
  const payload = {
    ...settings,
    title: $("title").value,
    author: $("author").value,
    front_matter: [...document.querySelectorAll('input[name="front_matter"]:checked')].map((box) =>
      Number(box.value),
    ),
  };
  saveSettings();
  stopPreview();

  const button = $("start-button");
  button.disabled = true;
  try {
    currentJob = await requestJson(`/api/jobs/${currentJob.id}/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showProgressStep();
    renderProgress(currentJob);
    $("progress-heading").focus();
    poll();
  } catch (error) {
    showAlert(error.message);
  } finally {
    button.disabled = false;
  }
}

// ----- step 4: progress ----------------------------------------------------------

function showProgressStep() {
  $("upload-step").hidden = true;
  $("review-step").hidden = true;
  $("settings-step").hidden = true;
  $("progress-step").hidden = false;
}

function renderProgress(job) {
  $("job-name").textContent = job.filename;
  const status = $("job-status");
  let label = STATUS_TEXT[job.status] || job.status;
  if (job.status === "queued" && job.queue_position) {
    label = `Waiting in the queue, ${job.queue_position} ahead`;
  }
  status.textContent = label;
  status.className = `status-${job.status}`;

  if (job.status !== lastAnnouncedStatus) {
    lastAnnouncedStatus = job.status;
    if (job.status === "failed") showAlert(`Conversion failed. ${job.error || ""}`);
    else if (job.status === "done") announce("Conversion finished. Your downloads are ready.");
    else if (job.status === "cancelled") announce("Conversion cancelled. Its files were deleted.");
    else announce(label);
  }

  const cancel = $("cancel-button");
  const wasVisible = !cancel.hidden;
  cancel.hidden = !job.can_cancel;
  cancel.disabled = job.status === "cancelling";
  // Keep keyboard focus on the page when the button it was on disappears.
  if (wasVisible && cancel.hidden && document.activeElement === document.body) {
    $("restart-button").focus();
  }

  const bar = $("job-progress");
  const { done, total } = job.progress;
  if (job.status === "done") {
    bar.max = 1;
    bar.value = 1;
    $("progress-text").textContent = "All tracks finished.";
  } else if (job.status === "running" && total > 0) {
    bar.max = total;
    bar.value = done;
    $("progress-text").textContent = `${done} of ${total} tracks finished.`;
  } else {
    bar.removeAttribute("value");
    const stopped = ["failed", "cancelled"].includes(job.status);
    $("progress-text").textContent = stopped ? "Stopped." : "Preparing…";
  }

  // The server sends only lines this page has not seen yet.
  const fresh = job.log.slice(Math.max(0, logEnd - job.log_start));
  logEnd = Math.max(logEnd, job.log_start + job.log.length);
  if (fresh.length > 0) {
    const log = $("log");
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    logLines = logLines.concat(fresh).slice(-MAX_LOG_LINES);
    log.textContent = logLines.join("\n");
    if (atBottom) log.scrollTop = log.scrollHeight;
  }

  $("downloads").hidden = job.files.length === 0;
  $("file-list").replaceChildren(
    ...job.files.map((file) => {
      const link = element("a", `${file.label}: ${file.name} (${formatSize(file.size)})`);
      link.href = file.url;
      link.download = file.name;
      const item = element("li");
      item.append(link);
      return item;
    }),
  );
  $("expiry").textContent = `Files are deleted from the server after ${job.expires_in_hours} hours.`;
}

async function cancelConversion() {
  if (!currentJob) return;
  if (!window.confirm("Stop converting this book? The audio made so far will be deleted.")) return;
  const button = $("cancel-button");
  button.disabled = true;
  try {
    currentJob = await requestJson(`/api/jobs/${currentJob.id}/cancel`, { method: "POST" });
    renderProgress(currentJob);
    poll();
  } catch (error) {
    showAlert(error.message);
    button.disabled = false;
  }
}

async function discardBook() {
  showAlert("");
  if (currentJob) {
    // Free the upload on the server; a failure here does not block the visitor.
    fetch(`/api/jobs/${currentJob.id}/cancel`, { method: "POST" }).catch(() => {});
  }
  resetToStart();
  $("upload-heading").focus();
}

// ----- polling and routing ------------------------------------------------------

// Catch up as soon as a background tab is shown again.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && currentJob && ACTIVE.includes(currentJob.status)) poll();
});

async function poll() {
  window.clearTimeout(pollTimer);
  if (!currentJob) return;
  try {
    const job = await requestJson(`/api/jobs/${currentJob.id}?log_from=${logEnd}`);
    currentJob = job;
    route(job);
    if (ACTIVE.includes(job.status)) {
      // Check less often while the page is in a background tab.
      const delay = document.hidden ? 10000 : job.status === "analysing" ? 1000 : 1500;
      pollTimer = window.setTimeout(poll, delay);
    }
  } catch (error) {
    if (/not found|expired/i.test(error.message)) {
      showAlert(error.message);
      resetToStart();
      return;
    }
    pollTimer = window.setTimeout(poll, 4000);
  }
}

function route(job) {
  if (job.status === "analysing") {
    $("analysing").hidden = false;
    return;
  }
  if (job.status === "ready") {
    if ($("review-step").hidden) renderReview(job);
    return;
  }
  if (job.status === "failed" && job.analysis === null) {
    showAlert(job.error || "The book could not be read.");
    resetToStart();
    return;
  }
  if ($("progress-step").hidden) showProgressStep();
  renderProgress(job);
}

function resetToStart() {
  window.clearTimeout(pollTimer);
  currentJob = null;
  logLines = [];
  logEnd = 0;
  $("log").textContent = "";
  lastAnnouncedStatus = "";
  history.replaceState(null, "", location.pathname);
  $("upload-form").reset();
  $("book").setCustomValidity("");
  $("upload-button").disabled = false;
  $("upload-button").textContent = "Upload and analyse";
  $("analysing").hidden = true;
  $("review-step").hidden = true;
  $("progress-step").hidden = true;
  $("upload-step").hidden = false;
  $("settings-step").hidden = false;
}

// ----- voice preview ------------------------------------------------------------

function stopPreview() {
  if (previewAudio) {
    previewAudio.pause();
    previewAudio.removeAttribute("src");
    previewAudio.load();
  }
  const button = $("preview-button");
  button.setAttribute("aria-pressed", "false");
  button.textContent = "Play voice preview";
}

function togglePreview() {
  const button = $("preview-button");
  if (button.getAttribute("aria-pressed") === "true") {
    stopPreview();
    announce("Preview stopped.");
    return;
  }
  if (!previewAudio) {
    previewAudio = new Audio();
    previewAudio.preload = "none";
    previewAudio.addEventListener("ended", stopPreview);
    previewAudio.addEventListener("error", () => {
      if (!previewAudio.getAttribute("src")) return;
      stopPreview();
      showAlert("The voice preview could not be played.");
    });
  }
  showAlert("");
  const params = new URLSearchParams({ voice: $("voice").value, rate: $("rate").value });
  previewAudio.src = `/api/preview?${params}`;
  button.setAttribute("aria-pressed", "true");
  button.textContent = "Stop voice preview";
  announce("Playing voice preview.");
  previewAudio.play().catch((error) => {
    if (error.name === "AbortError") return;
    stopPreview();
    showAlert("The voice preview could not be played.");
  });
}

// ----- start-up -----------------------------------------------------------------

function bindEvents() {
  for (const field of document.querySelectorAll("[data-error]")) setupValidation(field);
  setupDropZone();

  $("book").addEventListener("change", checkBookFile);
  $("upload-form").addEventListener("submit", uploadBook);
  $("convert-form").addEventListener("submit", startConversion);
  $("front-all").addEventListener("click", () => setFrontMatter(true));
  $("front-none").addEventListener("click", () => setFrontMatter(false));
  $("cancel-button").addEventListener("click", cancelConversion);
  $("discard-button").addEventListener("click", discardBook);
  $("restart-button").addEventListener("click", () => {
    showAlert("");
    resetToStart();
    $("upload-heading").focus();
  });
  $("preview-button").addEventListener("click", togglePreview);
  $("voice").addEventListener("change", () => { stopPreview(); saveSettings(); });
  $("rate").addEventListener("input", updateRate);
  $("rate").addEventListener("change", () => { stopPreview(); saveSettings(); });
  $("workers").addEventListener("change", () => { if ($("workers").validity.valid) saveSettings(); });
  for (const radio of document.querySelectorAll('input[name="bitrate"], input[name="output"]')) {
    radio.addEventListener("change", saveSettings);
  }
  for (const radio of document.querySelectorAll('input[name="theme"]')) {
    radio.addEventListener("change", () => {
      const choice = selectedValue("theme");
      storageSet(THEME_KEY, choice === "system" ? null : choice);
      applyTheme(choice);
    });
  }
  window.addEventListener("storage", (event) => {
    if (event.key === THEME_KEY) applyTheme(event.newValue);
  });
}

async function init() {
  bindEvents();
  try {
    await loadConfig();
  } catch (error) {
    showAlert(`The server could not be reached. ${error.message}`);
    return;
  }
  const saved = location.hash.slice(1);
  if (/^[0-9a-f]{32}$/.test(saved)) {
    currentJob = { id: saved };
    poll();
  }
}

init();
