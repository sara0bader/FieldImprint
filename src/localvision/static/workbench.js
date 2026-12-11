"use strict";

const $ = (id) => document.getElementById(id);
const localURL = (path) => new URL(path.replace(/^\/+/, ""), document.baseURI);
const state = {
  results: [], status: "", selected: null, pendingSelection: 0, pendingHistory: 0,
  tab: "fields", selectedLines: new Set(), busy: false, custom: null, uploadLimit: 25 * 1024 * 1024,
};
const statusNames = {ok: "Ready", review: "Needs review", failed: "Failed"};
const decisionNames = {pass: "Passed", passed: "Passed", match: "Matched", fail: "Failed", failed: "Failed", mismatch: "Mismatch", review: "Needs review", unknown: "Needs review", indeterminate: "Needs review"};
const defaultRules = {
  name: "Custom text search",
  fields: [{name: "label", type: "keyword", keywords: ["calibration"], threshold: 0.85, required: true}],
};

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

async function api(path, options = {}) {
  const response = await fetch(localURL(path), options);
  const contentType = response.headers.get("Content-Type") || "";
  if (!contentType.includes("application/json")) throw new Error("The workspace returned an unexpected response.");
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The workspace could not complete this request.");
  return data;
}

function post(path, body) {
  return api(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-LocalVision-Request": "1"},
    body: JSON.stringify(body),
  });
}

function showNotice(message = "", error = false) {
  const notice = $("notice");
  notice.textContent = message;
  notice.dataset.error = String(error);
  notice.hidden = !message;
}

function setBusy(busy) {
  state.busy = busy;
  for (const id of ["choose-files", "add-url", "profile", "edit-rules", "run-all", "open-sample", "show-demos"]) $(id).disabled = busy;
  for (const button of $("demo-gallery").querySelectorAll("button")) button.disabled = busy;
  $("drop-zone").setAttribute("aria-busy", String(busy));
}

function labelEngine(engine) {
  if (!engine) return "Local processing";
  const lowered = String(engine).toLowerCase();
  if (lowered.includes("vision") || lowered.includes("apple")) return "Apple Vision";
  if (lowered.includes("tesseract")) return "Tesseract OCR";
  return engine;
}

function updateExports() {
  const params = new URLSearchParams();
  const query = $("search").value.trim();
  if (query) params.set("q", query);
  if (state.status) params.set("status", state.status);
  for (const format of ["csv", "json"]) {
    params.set("format", format);
    $("export-" + format).href = localURL("api/export?" + params);
  }
  return params;
}

async function loadHistory() {
  const sequence = ++state.pendingHistory;
  const params = updateExports();
  params.delete("format");
  try {
    const data = await api("api/jobs?" + params);
    if (sequence !== state.pendingHistory) return;
    state.results = data.results;
    drawHistory();
  } catch (error) {
    if (sequence === state.pendingHistory) showNotice(error.message, true);
  }
}

function drawHistory() {
  const history = $("history");
  const empty = $("history-empty");
  const count = $("result-count");
  count.hidden = !state.results.length;
  count.textContent = state.results.length;
  empty.hidden = !!state.results.length;
  empty.textContent = $("search").value.trim() || state.status ? "No photos match these filters." : "Processed photos will appear here.";
  const items = state.results.map((result) => {
    const item = element("li");
    const button = element("button", "history-item");
    button.type = "button";
    button.setAttribute("aria-current", String(result.id === state.selected?.id));
    button.append(element("span", "history-name", result.filename));
    if (result.status !== "ok") {
      const status = element("span", "history-info", statusNames[result.status] || result.status);
      status.dataset.status = result.status;
      button.append(status);
    }
    button.addEventListener("click", () => openResult(result.id, null, true));
    item.append(button);
    return item;
  });
  history.replaceChildren(...items);
  updateNavigation();
}

function updateNavigation() {
  const index = state.results.findIndex((entry) => entry.id === state.selected?.id);
  $("prev-result").disabled = index <= 0;
  $("next-result").disabled = index < 0 || index >= state.results.length - 1;
}

function moveResult(direction) {
  const index = state.results.findIndex((entry) => entry.id === state.selected?.id);
  const result = state.results[index + direction];
  if (index >= 0 && result) openResult(result.id);
}

async function openResult(id, supplied = null, scroll = false) {
  const sequence = ++state.pendingSelection;
  try {
    const result = supplied || await api("api/jobs/" + id);
    if (sequence !== state.pendingSelection) return;
    state.selected = result;
    state.selectedLines = new Set();
    drawResult(result);
    drawHistory();
    if (scroll && window.matchMedia("(max-width: 780px)").matches) {
      setLibrary(false);
      $("result").scrollIntoView({block: "start"});
    }
  } catch (error) {
    if (sequence === state.pendingSelection) showNotice(error.message, true);
  }
}

function displayValue(value) {
  if (value === null || value === undefined) return "Missing";
  if (Array.isArray(value)) return value.map(displayValue).join("\n");
  if (typeof value === "object") return JSON.stringify(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

function humanField(name) {
  const words = name.replaceAll("_", " ");
  return words ? words[0].toUpperCase() + words.slice(1) : words;
}

function statusBadge(label, status) {
  const badge = element("span", "status", label);
  badge.dataset.status = status;
  return badge;
}

function drawResult(result) {
  $("empty-view").hidden = true;
  $("result").hidden = false;
  $("inspector").hidden = false;
  $("show-demos").hidden = false;
  $("selected-name").textContent = result.filename;
  $("selected-status").textContent = statusNames[result.status] || result.status;
  $("selected-status").dataset.status = result.status;
  const details = [result.profile];
  if (result.cached) details.push("Reused OCR");
  if (result.orientation) details.push(`${result.orientation}° rotation detected`);
  $("selected-meta").textContent = details.filter(Boolean).join(" · ");

  const preview = $("image");
  const path = localURL(`api/jobs/${result.id}/image`);
  preview.alt = `Original photo: ${result.filename}`;
  preview.onload = () => {
    $("image-stage").hidden = false;
    $("image-empty").hidden = true;
  };
  preview.onerror = () => {
    $("image-stage").hidden = true;
    $("image-empty").hidden = false;
    fetch(path, {method: "HEAD"}).then((response) => {
      if (state.selected?.id === result.id) $("open-image").hidden = !response.ok;
    }).catch(() => {
      if (state.selected?.id === result.id) $("open-image").hidden = true;
    });
  };
  $("image-stage").hidden = true;
  $("image-empty").hidden = true;
  preview.src = path;
  $("open-image").href = path;
  $("open-image").hidden = false;
  drawBoxes(result.lines || []);
  drawFields(result);
  drawText(result);
  const hasFields = Object.keys(result.fields || {}).length || result.error || result.review_reasons?.length || result.decisions?.length;
  setTab(hasFields ? "fields" : "ocr");
}

function drawBoxes(lines) {
  const availableBoxes = lines.flatMap((line, index) => {
    if (!Array.isArray(line.box) || line.box.length !== 4 || !line.box.every(Number.isFinite)) return [];
    const [x, y, width, height] = line.box;
    const box = element("span", "text-box");
    box.dataset.index = index;
    box.style.left = `${x * 100}%`;
    box.style.top = `${y * 100}%`;
    box.style.width = `${width * 100}%`;
    box.style.height = `${height * 100}%`;
    return [box];
  });
  $("boxes").replaceChildren(...availableBoxes);
  $("show-boxes").disabled = !availableBoxes.length;
  updateBoxes();
}

function updateBoxes() {
  $("boxes").hidden = !$("show-boxes").checked;
  for (const box of $("boxes").children) box.classList.toggle("active", state.selectedLines.has(Number(box.dataset.index)));
}

function highlightLines(indices, toggle = true) {
  const selected = toggle && indices.length > 0 && indices.every((index) => state.selectedLines.has(index)) && state.selectedLines.size === indices.length;
  state.selectedLines = new Set(selected ? [] : indices);
  if (state.selectedLines.size) $("show-boxes").checked = true;
  updateBoxes();
  for (const line of $("ocr-lines").querySelectorAll(".ocr-line")) {
    line.setAttribute("aria-pressed", String(state.selectedLines.has(Number(line.dataset.index))));
  }
  for (const source of $("fields").querySelectorAll(".evidence-link")) {
    const selected = source.dataset.indices.split(",").map(Number);
    source.setAttribute("aria-pressed", String(selected.length === state.selectedLines.size && selected.every((index) => state.selectedLines.has(index))));
  }
}

function confidenceText(confidence) {
  return typeof confidence === "number" && Number.isFinite(confidence) ? `${Math.round(confidence * 100)}% confidence` : "";
}

function weakestLineAction(result) {
  const lines = result.lines || [];
  const weakest = lines.reduce((lowest, line, index) => {
    if (Number.isFinite(line.confidence) && (lowest < 0 || line.confidence < lines[lowest].confidence)) return index;
    return lowest;
  }, -1);
  if (weakest < 0) return null;
  const action = element("button", "text-button review-action", "Show least certain text");
  action.type = "button";
  action.addEventListener("click", () => {
    setTab("ocr");
    highlightLines([weakest], false);
    $("ocr-lines").querySelector(`[data-index="${weakest}"]`)?.focus();
  });
  return action;
}

function drawFields(result) {
  const summary = $("result-errors");
  summary.replaceChildren();
  if (result.error || result.review_reasons?.length) {
    const alert = element("div", "result-alert");
    alert.dataset.error = String(Boolean(result.error));
    alert.append(element("strong", "", result.error || "Check this result"));
    const list = element("ul");
    for (const reason of result.review_reasons || []) {
      if (reason !== result.error) list.append(element("li", "", reason));
    }
    if (list.childElementCount) alert.append(list);
    if (result.review_reasons?.includes("Some text was recognized with low confidence.")) {
      const action = weakestLineAction(result);
      if (action) alert.append(action);
    }
    summary.append(alert);
  }

  const items = Object.entries(result.fields || {}).map(([name, value]) => {
    const row = element("div", "field");
    const details = element("dd");
    details.append(element("div", "", displayValue(value)));
    const confirmation = result.confirmed_by?.[name];
    if (confirmation) {
      details.append(element("small", "decision-details", `Read with low confidence, confirmed by “${confirmation}”`));
    }
    for (const entry of result.evidence?.[name] || []) {
      const indices = (entry.line_indices || []).filter(Number.isInteger);
      if (!indices.length) continue;
      const text = entry.text || "Show source text";
      const lookalikes = entry.lookalikes_replaced ? "look-alike letters read as Latin" : "";
      const label = [text, confidenceText(entry.confidence), lookalikes].filter(Boolean).join(" · ");
      const source = element("button", "text-button evidence-link", label);
      source.type = "button";
      source.title = "Highlight source text in photo";
      source.dataset.indices = indices.join(",");
      source.setAttribute("aria-pressed", "false");
      source.addEventListener("click", () => highlightLines(indices));
      details.append(source);
    }
    row.append(element("dt", "", humanField(name)), details);
    return row;
  });
  $("fields").replaceChildren(...items);
  $("fields-empty").hidden = !!items.length || !!result.error;
  $("fields-empty").textContent = "There are no extracted fields for this photo.";

  const decisions = (result.decisions || []).map((decision) => {
    const row = element("li");
    const status = decision.status;
    const kind = ["pass", "passed", "match", "ok"].includes(status) ? "ok" : ["fail", "failed", "mismatch"].includes(status) ? "failed" : "review";
    const label = element("div", "decision-label");
    label.append(element("span", "", decision.name || decision.field));
    if (decision.expected !== undefined) {
      label.append(element("small", "decision-details", `Expected ${displayValue(decision.expected)} · Found ${displayValue(decision.actual)}`));
    }
    if (decision.reason) label.append(element("small", "decision-details", decision.reason));
    row.append(label, statusBadge(decisionNames[status] || status, kind));
    return row;
  });
  $("decisions").hidden = !decisions.length;
  $("decision-list").replaceChildren(...decisions);
}

function drawText(result) {
  const lines = result.lines || [];
  const label = `${lines.length} ${lines.length === 1 ? "line" : "lines"}`;
  $("line-count").textContent = label;
  $("copy-text").disabled = !result.text;
  $("ocr-empty").hidden = Boolean(lines.length || result.text);
  const nodes = lines.map((line, index) => {
    const item = element("li");
    const button = element("button", "ocr-line");
    button.type = "button";
    button.dataset.index = index;
    button.setAttribute("aria-pressed", "false");
    button.append(element("span", "ocr-line-text", line.text), element("span", "confidence", confidenceText(line.confidence)));
    button.addEventListener("click", () => highlightLines([index]));
    item.append(button);
    return item;
  });
  if (!lines.length && result.text) nodes.push(element("li", "ocr-line-text", result.text));
  $("ocr-lines").replaceChildren(...nodes);
}

function setTab(tab, focus = false) {
  state.tab = tab;
  for (const button of document.querySelectorAll(".tab")) {
    const selected = button.dataset.tab === tab;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    $(button.getAttribute("aria-controls")).hidden = !selected;
    if (selected && focus) button.focus();
  }
}

function setLibrary(open) {
  const toggle = $("toggle-library");
  toggle.setAttribute("aria-expanded", String(open));
  toggle.firstChild.textContent = open ? "Hide photos " : "Show photos ";
}

function drawDemos(batches) {
  const gallery = $("demo-gallery");
  gallery.setAttribute("aria-busy", "false");
  $("run-all").hidden = batches.length < 2;
  const entries = batches.map((batch) => {
    const row = element("li");
    const button = element("button", "demo-option");
    button.type = "button";
    button.addEventListener("click", () => processDemo(batch.id));
    button.append(element("span", "demo-name", batch.name), element("span", "demo-description", batch.description));
    row.append(button);
    return row;
  });
  gallery.replaceChildren(...entries);
}

function resetFilters() {
  $("search").value = "";
  state.status = "";
  for (const button of document.querySelectorAll(".filter")) button.setAttribute("aria-pressed", String(!button.dataset.filter));
}

async function runTask(message, task) {
  if (state.busy) return;
  setBusy(true);
  showNotice(message);
  try {
    const {results, errors = []} = await task();
    if (results.length) {
      resetFilters();
      await loadHistory();
      const first = results.find((result) => result.status !== "failed") || results[0];
      await openResult(first.id, first, true);
    }
    const ready = results.filter((result) => result.status === "ok").length;
    const waiting = results.filter((result) => result.status === "review").length;
    const failed = results.length - ready - waiting;
    const summary = `${ready} ready · ${waiting} for review · ${failed + errors.length} failed`;
    showNotice([summary, ...errors].join(". "), Boolean(failed || errors.length));
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    setBusy(false);
  }
}

function currentRules() {
  const profile = $("profile").value;
  return profile === "custom" ? {config: state.custom} : {profile};
}

async function processFiles(files) {
  if (!files.length) return;
  const rules = currentRules();
  await runTask(`Processing ${files.length} ${files.length === 1 ? "photo" : "photos"}…`, async () => {
    const results = [];
    const errors = [];
    const config = rules.config ? new Blob([JSON.stringify(rules.config)]) : null;
    for (const [index, file] of files.entries()) {
      showNotice(`Processing ${index + 1} of ${files.length} · ${file.name}`);
      try {
        if (file.size > state.uploadLimit) throw new Error(`The photo exceeds ${Math.floor(state.uploadLimit / 1024 / 1024)} MB.`);
        const params = new URLSearchParams({name: file.name, profile: rules.profile || ""});
        const headers = {"Content-Type": "application/octet-stream", "X-LocalVision-Request": "1"};
        if (config) headers["X-LocalVision-Rules-Length"] = String(config.size);
        const body = config ? new Blob([config, file]) : file;
        results.push(await api("api/upload?" + params, {method: "POST", headers, body}));
      } catch (error) {
        errors.push(`${file.name}: ${error.message}`);
      }
    }
    return {results, errors};
  });
}

function processDemo(batch) {
  $("demo-panel").close();
  return runTask("Processing the example photos…", () => post("api/demo", {batch}));
}

async function openRules() {
  $("rules-error").hidden = true;
  const profile = $("profile").value;
  let draft = state.custom || defaultRules;
  if (profile !== "custom" && profile !== "text") {
    try {
      const data = await api("api/profiles/" + encodeURIComponent(profile));
      if (data.config) draft = data.config;
    } catch (error) {
      showNotice(error.message, true);
    }
  }
  $("rules-json").value = JSON.stringify(draft, null, 2);
  $("rules-dialog").showModal();
}

async function applyRules(event) {
  event.preventDefault();
  const message = $("rules-error");
  try {
    const config = JSON.parse($("rules-json").value);
    const data = await post("api/rules/validate", config);
    state.custom = config;
    let option = $("profile").querySelector('option[value="custom"]');
    if (!option) {
      option = element("option", "", "");
      option.value = "custom";
      $("profile").append(option);
    }
    option.textContent = data.name || "Custom rules";
    $("profile").value = "custom";
    $("rules-dialog").close();
  } catch (error) {
    message.textContent = error.message;
    message.hidden = false;
  }
}

async function copyText() {
  try {
    await navigator.clipboard.writeText(state.selected?.text || "");
    $("copy-text").textContent = "Copied";
    window.setTimeout(() => { $("copy-text").textContent = "Copy text"; }, 1200);
  } catch {
    showNotice("Clipboard access is unavailable in this browser window.", true);
  }
}

function bindEvents() {
  let debounce;
  $("search").addEventListener("input", () => {
    updateExports();
    clearTimeout(debounce);
    debounce = setTimeout(loadHistory, 160);
  });
  for (const button of document.querySelectorAll(".filter")) {
    button.addEventListener("click", () => {
      for (const filter of document.querySelectorAll(".filter")) filter.setAttribute("aria-pressed", String(filter === button));
      state.status = button.dataset.filter;
      loadHistory();
    });
  }
  for (const button of document.querySelectorAll(".tab")) {
    button.addEventListener("click", () => setTab(button.dataset.tab));
    button.addEventListener("keydown", (event) => {
      const tabs = {ArrowLeft: "fields", ArrowRight: "ocr", Home: "fields", End: "ocr"};
      if (!tabs[event.key]) return;
      event.preventDefault();
      setTab(tabs[event.key], true);
    });
  }
  for (const button of document.querySelectorAll("[data-close]")) {
    button.addEventListener("click", () => $(button.dataset.close).close());
  }
  const zone = $("drop-zone");
  for (const name of ["dragenter", "dragover"]) {
    zone.addEventListener(name, (event) => {
      event.preventDefault();
      if (!state.busy) zone.classList.add("dragging");
    });
  }
  zone.addEventListener("dragleave", (event) => {
    if (!zone.contains(event.relatedTarget)) zone.classList.remove("dragging");
  });
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    zone.classList.remove("dragging");
    processFiles(Array.from(event.dataTransfer.files));
  });
  document.addEventListener("dragover", (event) => {
    if (event.dataTransfer.types.includes("Files")) event.preventDefault();
  });
  document.addEventListener("drop", (event) => {
    if (event.dataTransfer.types.includes("Files")) event.preventDefault();
  });
  $("choose-files").addEventListener("click", () => $("file-input").click());
  $("file-input").addEventListener("change", (event) => {
    processFiles(Array.from(event.target.files));
    event.target.value = "";
  });
  $("add-url").addEventListener("click", () => $("url-dialog").showModal());
  $("url-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const url = $("image-url").value.trim();
    $("url-dialog").close();
    runTask("Fetching and processing the photo…", async () => ({results: [await post("api/url", {url, ...currentRules()})]}));
  });
  $("edit-rules").addEventListener("click", openRules);
  $("rules-form").addEventListener("submit", applyRules);
  $("import-rules").addEventListener("click", () => $("rules-file").click());
  $("rules-file").addEventListener("change", async (event) => {
    const [file] = event.target.files;
    if (!file) return;
    try {
      if (file.size > 128 * 1024) throw new Error("The rules file exceeds 128 KB.");
      $("rules-json").value = await file.text();
      $("rules-error").hidden = true;
    } catch (error) {
      $("rules-error").textContent = error.message;
      $("rules-error").hidden = false;
    } finally {
      event.target.value = "";
    }
  });
  for (const id of ["show-demos", "open-sample"]) {
    $(id).addEventListener("click", () => $("demo-panel").showModal());
  }
  $("toggle-library").addEventListener("click", (event) => setLibrary(event.currentTarget.getAttribute("aria-expanded") !== "true"));
  $("run-all").addEventListener("click", () => processDemo("all"));
  $("prev-result").addEventListener("click", () => moveResult(-1));
  $("next-result").addEventListener("click", () => moveResult(1));
  $("show-boxes").addEventListener("change", updateBoxes);
  $("copy-text").addEventListener("click", copyText);
  for (const link of $("export-menu").querySelectorAll("a")) link.addEventListener("click", () => { $("export-menu").open = false; });
}

async function start() {
  bindEvents();
  try {
    const config = await api("api/config");
    $("engine").textContent = labelEngine(config.engine);
    if (config.cloud_preview) {
      $("engine-location").textContent = "Cloud layout preview · Photos are processed in this workspace";
    }
    state.uploadLimit = config.upload_limit;
    $("profile").replaceChildren();
    for (const profile of config.profiles) {
      const option = element("option", "", profile.name);
      option.value = profile.id;
      option.title = profile.description || "";
      $("profile").append(option);
    }
    $("profile").value = "text";
    if (config.download_url) {
      $("download-project").href = localURL(config.download_url);
      $("download-project").hidden = false;
    }
    drawDemos(config.demos.filter((batch) => batch.id !== "all"));
    await loadHistory();
    if (!state.selected) {
      const params = new URLSearchParams(window.location.search);
      const requestedPhoto = params.get("photo");
      const requestedId = /^\d{1,18}$/.test(requestedPhoto || "") ? requestedPhoto : null;
      const requested = state.results.find((result) => String(result.id) === requestedPhoto || result.filename === requestedPhoto);
      const fiberSample = config.cloud_preview && state.results.find((result) => result.filename === "fiber-label.jpg" && result.status === "ok");
      const id = requestedId || (requested || fiberSample || state.results[0])?.id;
      if (id) await openResult(id);
      if (state.selected && params.get("tab") === "ocr") setTab("ocr");
    }
  } catch (error) {
    $("demo-gallery").setAttribute("aria-busy", "false");
    showNotice(error.message, true);
  }
}

start();
