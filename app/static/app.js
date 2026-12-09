// Vanilla JavaScript frontend for the City Council Invoice Checker.
// Security rule: never insert untrusted extracted data with innerHTML.
// All dynamic values are rendered using textContent and safe DOM nodes.

const MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024;

const VERDICT_CONFIG = {
  SAFE_TO_REVIEW_QUICKLY: {
    cssClass: "verdict-pass",
    symbol: "✓",
    label: "SAFE TO REVIEW QUICKLY",
    heading: "Looks consistent — still check before paying.",
  },
  NEEDS_REVIEW: {
    cssClass: "verdict-warn",
    symbol: "!",
    label: "NEEDS REVIEW",
    heading: "Needs a human look.",
  },
  DO_NOT_PAY_YET: {
    cssClass: "verdict-fail",
    symbol: "✕",
    label: "DO NOT PAY YET",
    heading: "Do not pay yet.",
  },
};

const EXTRACTED_FIELD_DEFS = [
  { key: "vendor_name", label: "Vendor name", isMoney: false },
  { key: "vendor_address", label: "Vendor address", isMoney: false },
  { key: "invoice_number", label: "Invoice number", isMoney: false },
  { key: "invoice_date", label: "Invoice date", isMoney: false },
  { key: "due_date", label: "Due date", isMoney: false },
  { key: "currency", label: "Currency", isMoney: false },
  { key: "purchase_order", label: "Purchase order", isMoney: false },
  { key: "subtotal", label: "Subtotal", isMoney: true },
  { key: "tax", label: "Tax", isMoney: true },
  { key: "total", label: "Total", isMoney: true },
  { key: "document_type", label: "Document type", isMoney: false },
];

const state = {
  selectedFile: null,
  previewUrl: null,
  analysis: null,
  recordedCurrentUpload: false,
  isBusy: false,
  cooldownActive: false,
  isRefreshingHistory: false,
};

const els = {};

function cacheElements() {
  const ids = [
    "server-status",
    "drop-zone",
    "file-input",
    "browse-btn",
    "reset-upload-btn",
    "file-meta",
    "file-name",
    "file-size",
    "analyze-btn",
    "upload-error",
    "preview-empty",
    "pdf-preview",
    "image-preview",
    "preview-unsupported",
    "review-empty",
    "loading-panel",
    "loading-stage",
    "loading-subtitle",
    "analysis-error-panel",
    "analysis-error-message",
    "retry-analyze-btn",
    "results-container",
    "verdict-banner",
    "verdict-icon",
    "verdict-code",
    "verdict-heading",
    "verdict-reasons",
    "duplicates-list",
    "fields-grid",
    "line-items-body",
    "checks-groups",
    "record-help",
    "record-btn",
    "record-feedback",
    "refresh-history-btn",
    "history-status",
    "history-error",
    "history-body",
  ];
  for (const id of ids) {
    els[id] = document.getElementById(id);
  }
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function revokePreviewUrl() {
  if (state.previewUrl) {
    URL.revokeObjectURL(state.previewUrl);
    state.previewUrl = null;
  }
  els["pdf-preview"].removeAttribute("src");
  els["image-preview"].removeAttribute("src");
}

const DEFAULT_RECORD_HELP =
  "Analyzing an invoice does not save it. Click only after reviewing the document above.";

function hasConfirmedDuplicate(analysis) {
  if (!analysis || !Array.isArray(analysis.duplicates)) return false;
  return analysis.duplicates.some(
    (d) => d.match_type === "EXACT_FILE" || d.match_type === "SAME_VENDOR_INVOICE"
  );
}

const ANALYZE_STAGES = [
  {
    delayMs: 0,
    title: "Reading invoice...",
    subtitle: "Preparing uploaded PDF or image bytes cleanly.",
  },
  {
    delayMs: 400,
    title: "Extracting invoice fields...",
    subtitle: "Parsing structured invoice fields and line items.",
  },
  {
    delayMs: 2200,
    title: "Checking calculations and duplicates...",
    subtitle: "Verifying Decimal arithmetic, dates, and SQLite history.",
  },
];

let analyzeStageTimers = [];
let cooldownCountdownTimer = null;

function clearCooldownCountdown() {
  if (cooldownCountdownTimer !== null) {
    clearInterval(cooldownCountdownTimer);
    cooldownCountdownTimer = null;
  }
}

function clearAnalyzeStageTimers() {
  for (const id of analyzeStageTimers) {
    clearTimeout(id);
  }
  analyzeStageTimers = [];
}

function startAnalyzeStageMessages() {
  clearAnalyzeStageTimers();
  for (const stage of ANALYZE_STAGES) {
    if (stage.delayMs === 0) {
      els["loading-stage"].textContent = stage.title;
      els["loading-subtitle"].textContent = stage.subtitle;
    } else {
      const timerId = setTimeout(() => {
        if (state.isBusy && !els["loading-panel"].hidden) {
          els["loading-stage"].textContent = stage.title;
          els["loading-subtitle"].textContent = stage.subtitle;
        }
      }, stage.delayMs);
      analyzeStageTimers.push(timerId);
    }
  }
}

function setBusy(busy, isAnalyzing = false) {
  state.isBusy = busy;
  const confirmedDuplicate = hasConfirmedDuplicate(state.analysis);
  const blockAnalyze = busy || !state.selectedFile || state.cooldownActive;
  els["browse-btn"].disabled = busy;
  els["analyze-btn"].disabled = blockAnalyze;
  els["retry-analyze-btn"].disabled = blockAnalyze;
  els["reset-upload-btn"].disabled = busy;
  els["refresh-history-btn"].disabled = busy || state.isRefreshingHistory;
  els["record-btn"].disabled =
    busy || !state.analysis || state.recordedCurrentUpload || confirmedDuplicate;
  els["loading-panel"].hidden = !(busy && isAnalyzing);
  if (busy && isAnalyzing) {
    startAnalyzeStageMessages();
  } else {
    clearAnalyzeStageTimers();
  }
}

function showUploadError(message) {
  els["upload-error"].textContent = message;
  els["upload-error"].hidden = false;
}

function clearUploadError() {
  els["upload-error"].textContent = "";
  els["upload-error"].hidden = true;
}

function formatCooldownMessage(seconds) {
  const unit = seconds === 1 ? "second" : "seconds";
  return `Invoice analysis is temporarily cooling down after repeated service overload. Your invoice has not been recorded. Please try again in ${seconds} ${unit}.`;
}

function showAnalysisError(message, retryAfterSeconds = null) {
  clearCooldownCountdown();
  state.cooldownActive = false;
  els["review-empty"].hidden = true;
  els["results-container"].hidden = true;

  const match =
    typeof message === "string"
      ? message.match(/Please try again in (\d+) second/i)
      : null;
  let remaining =
    typeof retryAfterSeconds === "number" &&
    Number.isFinite(retryAfterSeconds) &&
    retryAfterSeconds > 0
      ? Math.floor(retryAfterSeconds)
      : match
        ? parseInt(match[1], 10)
        : 0;

  if (Number.isFinite(remaining) && remaining > 0) {
    state.cooldownActive = true;
    const isCooldownMsg = typeof message === "string" && /cooling down/i.test(message);
    els["analysis-error-message"].textContent =
      isCooldownMsg || /temporarily (unavailable|busy)/i.test(String(message || ""))
        ? formatCooldownMessage(remaining)
        : message;
    els["analysis-error-panel"].hidden = false;

    const deadlineMs = Date.now() + remaining * 1000;
    cooldownCountdownTimer = setInterval(() => {
      const secsLeft = Math.max(0, Math.ceil((deadlineMs - Date.now()) / 1000));
      if (secsLeft <= 0) {
        clearCooldownCountdown();
        state.cooldownActive = false;
        els["analysis-error-message"].textContent =
          "Cooldown finished. Your invoice has not been recorded. Click Try again when ready.";
        setBusy(state.isBusy, false);
        if (els["retry-analyze-btn"]) {
          els["retry-analyze-btn"].textContent = "Try again";
        }
        return;
      }
      if (secsLeft !== remaining) {
        remaining = secsLeft;
        els["analysis-error-message"].textContent = formatCooldownMessage(remaining);
      }
    }, 250);
  } else {
    els["analysis-error-message"].textContent = message;
    els["analysis-error-panel"].hidden = false;
  }
}

function clearAnalysisError() {
  clearCooldownCountdown();
  state.cooldownActive = false;
  els["analysis-error-message"].textContent = "";
  els["analysis-error-panel"].hidden = true;
}

function showRecordFeedback(message, isError) {
  const el = els["record-feedback"];
  el.textContent = message;
  el.className = `alert ${isError ? "alert-error" : "alert-success"}`;
  el.hidden = false;
}

function clearRecordFeedback() {
  const el = els["record-feedback"];
  el.textContent = "";
  el.hidden = true;
}

async function extractErrorMessage(response, fallback) {
  try {
    const data = await response.json();
    if (data && typeof data.detail === "string" && data.detail.trim()) {
      return data.detail;
    }
  } catch (_) {
    // Response was not JSON; use clean fallback without exposing stack traces.
  }
  return `${fallback} (HTTP ${response.status}).`;
}

function renderPreview(file) {
  revokePreviewUrl();
  els["preview-empty"].hidden = true;
  els["pdf-preview"].hidden = true;
  els["image-preview"].hidden = true;
  els["preview-unsupported"].hidden = true;

  if (!file) {
    els["preview-empty"].hidden = false;
    return;
  }

  const lowerName = (file.name || "").toLowerCase();
  const isPdf = file.type === "application/pdf" || lowerName.endsWith(".pdf");
  const isImage =
    file.type === "image/png" ||
    file.type === "image/jpeg" ||
    lowerName.endsWith(".png") ||
    lowerName.endsWith(".jpg") ||
    lowerName.endsWith(".jpeg");

  if (isPdf) {
    state.previewUrl = URL.createObjectURL(file);
    els["pdf-preview"].src = state.previewUrl;
    els["pdf-preview"].hidden = false;
  } else if (isImage) {
    state.previewUrl = URL.createObjectURL(file);
    els["image-preview"].src = state.previewUrl;
    els["image-preview"].hidden = false;
  } else {
    els["preview-unsupported"].hidden = false;
  }
}

function selectFile(file) {
  if (!file || state.isBusy) return;

  clearUploadError();
  clearAnalysisError();
  clearRecordFeedback();
  state.selectedFile = file;
  state.analysis = null;
  state.recordedCurrentUpload = false;

  els["file-name"].textContent = file.name;
  els["file-size"].textContent = `(${formatBytes(file.size)})`;
  els["file-meta"].hidden = false;
  els["reset-upload-btn"].hidden = false;
  els["results-container"].hidden = true;
  els["review-empty"].hidden = false;
  els["record-help"].textContent = DEFAULT_RECORD_HELP;

  renderPreview(file);
  setBusy(false, false);

  if (file.size === 0) {
    showUploadError("This file is empty (0 bytes). Choose a valid PDF, PNG, or JPEG invoice.");
  } else if (file.size > MAX_FILE_SIZE_BYTES) {
    showUploadError("This file exceeds the 10 MB limit. Please choose a smaller invoice file.");
  }
}

function resetUpload() {
  if (state.isBusy) return;
  revokePreviewUrl();
  state.selectedFile = null;
  state.analysis = null;
  state.recordedCurrentUpload = false;
  els["file-input"].value = "";
  els["file-meta"].hidden = true;
  els["reset-upload-btn"].hidden = true;
  els["results-container"].hidden = true;
  els["review-empty"].hidden = false;
  clearUploadError();
  clearAnalysisError();
  clearRecordFeedback();
  els["record-help"].textContent = DEFAULT_RECORD_HELP;
  renderPreview(null);
  setBusy(false, false);
  els["drop-zone"].focus();
}

function makeStatusPill(status, textOverride) {
  const pill = document.createElement("span");
  const map = {
    pass: { cls: "status-pass", symbol: "✓", label: "PASS" },
    warn: { cls: "status-warn", symbol: "!", label: "WARN" },
    fail: { cls: "status-fail", symbol: "✕", label: "FAIL" },
  };
  const cfg = map[status] || map.warn;
  pill.className = `status-pill ${cfg.cls}`;
  pill.textContent = `${cfg.symbol} ${textOverride || cfg.label}`;
  return pill;
}

function renderVerdict(analysis) {
  const cfg = VERDICT_CONFIG[analysis.verdict] || VERDICT_CONFIG.NEEDS_REVIEW;
  const banner = els["verdict-banner"];
  banner.className = `verdict-banner ${cfg.cssClass}`;
  els["verdict-icon"].setAttribute("data-symbol", cfg.symbol);
  els["verdict-code"].textContent = cfg.label;
  els["verdict-heading"].textContent = cfg.heading;

  const reasonsEl = els["verdict-reasons"];
  reasonsEl.replaceChildren();
  const reasons = Array.isArray(analysis.reasons) ? analysis.reasons : [];
  if (reasons.length === 0) {
    const li = document.createElement("li");
    li.textContent = "All required fields, arithmetic, dates, and duplicate checks passed.";
    reasonsEl.appendChild(li);
  } else {
    for (const reason of reasons) {
      const li = document.createElement("li");
      li.textContent = reason;
      reasonsEl.appendChild(li);
    }
  }
}

function addMetaPair(container, label, value) {
  const cell = document.createElement("div");
  const strong = document.createElement("strong");
  strong.textContent = `${label}: `;
  const span = document.createElement("span");
  span.textContent = value;
  cell.append(strong, span);
  container.appendChild(cell);
}

function renderDuplicates(duplicates) {
  const container = els["duplicates-list"];
  container.replaceChildren();

  if (!Array.isArray(duplicates) || duplicates.length === 0) {
    const none = document.createElement("div");
    none.className = "dup-none";
    none.textContent = "✓ No matching invoices found in recorded history.";
    container.appendChild(none);
    return;
  }

  for (const dup of duplicates) {
    const isConfirmed =
      dup.match_type === "EXACT_FILE" || dup.match_type === "SAME_VENDOR_INVOICE";
    const card = document.createElement("div");
    card.className = `dup-card ${isConfirmed ? "dup-confirmed" : "dup-review"}`;

    const header = document.createElement("div");
    header.className = "dup-header";

    const title = document.createElement("strong");
    title.textContent = isConfirmed
      ? "✕ Confirmed Duplicate Match"
      : dup.match_type === "LIKELY_DUPLICATE"
        ? "! Likely Duplicate (Needs Human Review)"
        : "! Possible Duplicate (Needs Human Review)";

    const badge = document.createElement("span");
    badge.className = "dup-badge";
    const simText =
      dup.match_type === "POSSIBLE_DUPLICATE" && typeof dup.similarity === "number"
        ? ` (${Math.round(dup.similarity * 100)}% name match)`
        : "";
    badge.textContent = `${dup.match_type}${simText}`;

    header.append(title, badge);

    const msg = document.createElement("p");
    msg.style.margin = "0";
    msg.textContent = dup.message;

    const rec = dup.matched_record || {};
    const metaGrid = document.createElement("div");
    metaGrid.className = "dup-meta-grid";
    addMetaPair(metaGrid, "Earlier record ID", rec.id != null ? `#${rec.id}` : "Not found");
    addMetaPair(metaGrid, "Earlier filename", rec.filename || "Not found");
    addMetaPair(metaGrid, "Earlier date", rec.invoice_date || "Not found");
    addMetaPair(metaGrid, "Earlier total", rec.total != null ? String(rec.total) : "Not found");
    addMetaPair(metaGrid, "Earlier currency", rec.currency || "Not found");

    card.append(header, msg, metaGrid);
    container.appendChild(card);
  }
}

function renderExtractedFields(analysis) {
  const grid = els["fields-grid"];
  grid.replaceChildren();

  const invoice = analysis.invoice || {};
  const checks = Array.isArray(analysis.checks) ? analysis.checks : [];
  const reviewFlags = Array.isArray(invoice.review_flags) ? invoice.review_flags : [];

  for (const def of EXTRACTED_FIELD_DEFS) {
    const fieldObj = invoice[def.key] || {};
    const hasValue =
      fieldObj.value !== null &&
      fieldObj.value !== undefined &&
      String(fieldObj.value).trim() !== "";

    const fieldChecks = checks.filter(
      (c) => c.field === def.key && (c.status === "warn" || c.status === "fail")
    );
    const hasReviewFlag = reviewFlags.some((flag) => flag.startsWith(`${def.key}:`));
    const missingMetadata = hasValue && (!fieldObj.source_note || !fieldObj.confidence);
    const lowConfidence = hasValue && fieldObj.confidence === "low";
    const needsWarning =
      !hasValue || lowConfidence || missingMetadata || hasReviewFlag || fieldChecks.length > 0;

    const card = document.createElement("div");
    card.className = `field-card${needsWarning ? " field-flagged" : ""}`;

    const labelEl = document.createElement("div");
    labelEl.className = "field-label";
    labelEl.textContent = def.label;

    const valueEl = document.createElement("div");
    valueEl.className = `field-value${hasValue ? "" : " missing"}`;
    valueEl.textContent = hasValue ? String(fieldObj.value) : "Not found";

    card.append(labelEl, valueEl);

    if (def.isMoney) {
      const rawEl = document.createElement("div");
      rawEl.className = "field-raw";
      rawEl.textContent = `Printed text: ${fieldObj.raw_text || "Not found"}`;
      card.appendChild(rawEl);
    }

    const metaEl = document.createElement("div");
    metaEl.className = "field-meta";

    const confLine = document.createElement("span");
    confLine.textContent = `Confidence: ${fieldObj.confidence || "Not found"}`;

    const sourceLine = document.createElement("span");
    sourceLine.textContent = `Source: ${fieldObj.source_note || "Not found"}`;

    metaEl.append(confLine, sourceLine);
    card.appendChild(metaEl);

    const warningMessages = [];
    if (!hasValue) {
      warningMessages.push("Missing value — verify on document");
    }
    if (lowConfidence) {
      warningMessages.push("Low confidence — check carefully");
    }
    if (missingMetadata) {
      warningMessages.push("Missing source note or confidence");
    }
    if (hasReviewFlag) {
      warningMessages.push("Flagged during extraction audit");
    }

    if (warningMessages.length > 0) {
      const warnEl = document.createElement("div");
      warnEl.className = "field-warning";
      warnEl.textContent = `! ${warningMessages.join("; ")}`;
      card.appendChild(warnEl);
    }

    grid.appendChild(card);
  }
}

function renderLineItems(analysis) {
  const tbody = els["line-items-body"];
  tbody.replaceChildren();

  const items = analysis.invoice && Array.isArray(analysis.invoice.line_items)
    ? analysis.invoice.line_items
    : [];
  const checks = Array.isArray(analysis.checks) ? analysis.checks : [];

  if (items.length === 0) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 5;
    td.textContent = "Not found — no line items were extracted from this document.";
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  items.forEach((item, idx) => {
    const tr = document.createElement("tr");

    const descText =
      item.description && item.description.value ? item.description.value : "Not found";
    const qtyText =
      item.quantity && item.quantity.value !== null && item.quantity.value !== undefined
        ? String(item.quantity.value)
        : "Not found";
    const unitPriceText =
      item.unit_price && item.unit_price.raw_text
        ? item.unit_price.raw_text
        : item.unit_price && item.unit_price.value !== null && item.unit_price.value !== undefined
          ? String(item.unit_price.value)
          : "Not found";
    const amountText =
      item.amount && item.amount.raw_text
        ? item.amount.raw_text
        : item.amount && item.amount.value !== null && item.amount.value !== undefined
          ? String(item.amount.value)
          : "Not found";

    for (const cellValue of [descText, qtyText, unitPriceText, amountText]) {
      const td = document.createElement("td");
      td.textContent = cellValue;
      tr.appendChild(td);
    }

    const statusTd = document.createElement("td");
    const itemChecks = checks.filter((c) => c.field.startsWith(`line_items[${idx}].`));
    const failCheck = itemChecks.find((c) => c.status === "fail");
    const warnCheck = itemChecks.find((c) => c.status === "warn");
    const passCheck = itemChecks.find((c) => c.status === "pass");

    if (failCheck) {
      statusTd.appendChild(makeStatusPill("fail", "Mismatch"));
      const note = document.createElement("div");
      note.style.marginTop = "0.25rem";
      note.style.fontSize = "0.82rem";
      note.textContent = failCheck.message;
      statusTd.appendChild(note);
    } else if (warnCheck) {
      statusTd.appendChild(makeStatusPill("warn", "Needs check"));
      const note = document.createElement("div");
      note.style.marginTop = "0.25rem";
      note.style.fontSize = "0.82rem";
      note.textContent = warnCheck.message;
      statusTd.appendChild(note);
    } else if (passCheck) {
      statusTd.appendChild(makeStatusPill("pass", "Consistent"));
    } else {
      statusTd.appendChild(makeStatusPill("warn", "Not checked"));
    }

    tr.appendChild(statusTd);
    tbody.appendChild(tr);
  });
}

function renderChecks(checks) {
  const container = els["checks-groups"];
  container.replaceChildren();

  const safeChecks = Array.isArray(checks) ? checks : [];
  const groups = [
    { status: "fail", title: "Failures (Must Resolve Before Payment)", symbol: "✕", css: "check-fail" },
    { status: "warn", title: "Warnings (Needs Human Review)", symbol: "!", css: "check-warn" },
    { status: "pass", title: "Passed Checks", symbol: "✓", css: "check-pass" },
  ];

  for (const group of groups) {
    const matching = safeChecks.filter((c) => c.status === group.status);
    if (matching.length === 0) continue;

    const section = document.createElement("div");
    const heading = document.createElement("h4");
    heading.className = "check-group-title";
    heading.textContent = `${group.symbol} ${group.title} (${matching.length})`;
    section.appendChild(heading);

    const ul = document.createElement("ul");
    ul.className = "checks-list";

    for (const check of matching) {
      const li = document.createElement("li");
      li.className = `check-item ${group.css}`;

      const pill = makeStatusPill(group.status);
      const textWrap = document.createElement("div");

      const fieldTag = document.createElement("span");
      fieldTag.className = "check-field";
      fieldTag.textContent = `[${check.field}] `;

      const msgSpan = document.createElement("span");
      msgSpan.textContent = check.message;

      textWrap.append(fieldTag, msgSpan);
      li.append(pill, textWrap);
      ul.appendChild(li);
    }

    section.appendChild(ul);
    container.appendChild(section);
  }
}

function renderAnalysis(analysis) {
  state.analysis = analysis;
  els["loading-panel"].hidden = true;
  clearAnalysisError();
  els["review-empty"].hidden = true;
  els["results-container"].hidden = false;

  renderVerdict(analysis);
  renderDuplicates(analysis.duplicates);
  renderExtractedFields(analysis);
  renderLineItems(analysis);
  renderChecks(analysis.checks);

  if (hasConfirmedDuplicate(analysis)) {
    els["record-help"].textContent =
      "Recording disabled: this invoice matches a confirmed duplicate already in reviewed history (EXACT_FILE or SAME_VENDOR_INVOICE) and cannot be recorded again.";
  } else {
    els["record-help"].textContent = DEFAULT_RECORD_HELP;
  }

  setBusy(false, false);
}

async function analyzeSelectedFile() {
  if (!state.selectedFile || state.isBusy || state.cooldownActive) return;

  if (state.selectedFile.size === 0) {
    showUploadError("Cannot analyze an empty file (0 bytes).");
    return;
  }
  if (state.selectedFile.size > MAX_FILE_SIZE_BYTES) {
    showUploadError("Cannot analyze a file larger than 10 MB.");
    return;
  }

  clearUploadError();
  clearAnalysisError();
  clearRecordFeedback();
  state.analysis = null;
  state.recordedCurrentUpload = false;
  els["review-empty"].hidden = true;
  els["results-container"].hidden = true;
  setBusy(true, true);

  const formData = new FormData();
  formData.append("file", state.selectedFile);

  try {
    const response = await fetch("/analyze", {
      method: "POST",
      body: formData,
    });
    if (!response.ok) {
      const msg = await extractErrorMessage(response, "Unable to analyze invoice");
      const retryHeader = response.headers ? response.headers.get("Retry-After") : null;
      const parsedRetry = retryHeader !== null ? parseInt(retryHeader, 10) : NaN;
      const retryAfterSeconds =
        Number.isFinite(parsedRetry) && parsedRetry > 0 ? parsedRetry : null;
      clearUploadError();
      showAnalysisError(msg, retryAfterSeconds);
      return;
    }
    const analysis = await response.json();
    renderAnalysis(analysis);
  } catch (_) {
    const netMsg = "Could not reach the server to analyze this invoice. Please try again.";
    clearUploadError();
    showAnalysisError(netMsg);
  } finally {
    setBusy(false, false);
  }
}

async function recordReviewedInvoice() {
  if (
    !state.selectedFile ||
    !state.analysis ||
    state.isBusy ||
    state.recordedCurrentUpload ||
    hasConfirmedDuplicate(state.analysis)
  ) {
    return;
  }

  clearRecordFeedback();
  setBusy(true, false);

  const formData = new FormData();
  formData.append("file", state.selectedFile);
  if (state.analysis.analysis_id) {
    formData.append("analysis_id", state.analysis.analysis_id);
  }
  formData.append("invoice_json", JSON.stringify(state.analysis.invoice));

  try {
    const response = await fetch("/records", {
      method: "POST",
      body: formData,
    });
    if (!response.ok) {
      const msg = await extractErrorMessage(response, "Could not record invoice");
      showRecordFeedback(msg, true);
      return;
    }
    const record = await response.json();
    state.recordedCurrentUpload = true;
    showRecordFeedback(
      `Recorded as reviewed (Record #${record.id}, status: ${record.status}).`,
      false
    );
    await loadHistory({ announce: true });
  } catch (_) {
    showRecordFeedback("Could not reach the server to save this invoice record.", true);
  } finally {
    setBusy(false, false);
  }
}

function renderHistory(records) {
  const tbody = els["history-body"];
  tbody.replaceChildren();

  if (!Array.isArray(records) || records.length === 0) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 9;
    td.textContent = "No reviewed invoices have been recorded yet.";
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  for (const rec of records) {
    const tr = document.createElement("tr");
    const cells = [
      rec.id != null ? `#${rec.id}` : "Not found",
      rec.vendor_normalized || "Not found",
      rec.invoice_number_normalized || "Not found",
      rec.invoice_date || "Not found",
      rec.total !== null && rec.total !== undefined ? String(rec.total) : "Not found",
      rec.currency || "Not found",
      rec.filename || "Not found",
      rec.status || "Not found",
      rec.created_at || "Not found",
    ];
    for (const value of cells) {
      const td = document.createElement("td");
      td.textContent = value;
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
}

function setHistoryRefreshing(refreshing) {
  state.isRefreshingHistory = refreshing;
  const btn = els["refresh-history-btn"];
  const statusEl = els["history-status"];
  if (btn) {
    btn.disabled = state.isBusy || refreshing;
    btn.textContent = refreshing ? "Refreshing..." : "Refresh history";
    btn.setAttribute("aria-busy", refreshing ? "true" : "false");
  }
  if (statusEl && refreshing) {
    statusEl.textContent = "Refreshing recorded invoice history...";
    statusEl.hidden = false;
  }
}

async function loadHistory({ announce = false } = {}) {
  if (state.isRefreshingHistory) {
    return false;
  }

  const errorEl = els["history-error"];
  const statusEl = els["history-status"];
  if (errorEl) {
    errorEl.textContent = "";
    errorEl.hidden = true;
  }
  setHistoryRefreshing(true);

  try {
    const response = await fetch("/records", {
      method: "GET",
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) {
      const msg = await extractErrorMessage(response, "Could not load recorded history");
      if (errorEl) {
        errorEl.textContent = msg;
        errorEl.hidden = false;
      }
      if (statusEl) {
        statusEl.textContent = "";
        statusEl.hidden = true;
      }
      return false;
    }

    const records = await response.json();
    if (!Array.isArray(records)) {
      throw new Error("Invalid history response format");
    }
    renderHistory(records);

    if (statusEl) {
      if (announce) {
        const countLabel = records.length === 1 ? "1 record" : `${records.length} records`;
        statusEl.textContent = `History refreshed (${countLabel}).`;
        statusEl.hidden = false;
      } else {
        statusEl.textContent = "";
        statusEl.hidden = true;
      }
    }
    return true;
  } catch (_) {
    if (errorEl) {
      errorEl.textContent = "Could not reach the server to load history.";
      errorEl.hidden = false;
    }
    if (statusEl) {
      statusEl.textContent = "";
      statusEl.hidden = true;
    }
    return false;
  } finally {
    setHistoryRefreshing(false);
  }
}

async function checkHealth() {
  try {
    const response = await fetch("/health");
    if (!response.ok) throw new Error("unhealthy");
    const data = await response.json();
    els["server-status"].textContent = `Server: ${data.status}`;
  } catch (_) {
    els["server-status"].textContent = "Server: unavailable";
  }
}

function wireEvents() {
  const dropZone = els["drop-zone"];
  const fileInput = els["file-input"];

  els["browse-btn"].addEventListener("click", (event) => {
    event.stopPropagation();
    if (!state.isBusy) fileInput.click();
  });

  dropZone.addEventListener("click", () => {
    if (!state.isBusy) fileInput.click();
  });

  dropZone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !state.isBusy) {
      event.preventDefault();
      fileInput.click();
    }
  });

  dropZone.addEventListener("dragover", (event) => {
    event.preventDefault();
    if (!state.isBusy) dropZone.classList.add("drag-over");
  });

  dropZone.addEventListener("dragleave", () => {
    dropZone.classList.remove("drag-over");
  });

  dropZone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropZone.classList.remove("drag-over");
    if (state.isBusy) return;
    const files = event.dataTransfer && event.dataTransfer.files;
    if (files && files.length > 0) {
      selectFile(files[0]);
    }
  });

  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files.length > 0) {
      selectFile(fileInput.files[0]);
    }
  });

  if (els["analyze-btn"]) {
    els["analyze-btn"].addEventListener("click", analyzeSelectedFile);
  }
  if (els["retry-analyze-btn"]) {
    els["retry-analyze-btn"].addEventListener("click", analyzeSelectedFile);
  }
  if (els["reset-upload-btn"]) {
    els["reset-upload-btn"].addEventListener("click", resetUpload);
  }
  if (els["record-btn"]) {
    els["record-btn"].addEventListener("click", recordReviewedInvoice);
  }
  if (els["refresh-history-btn"]) {
    els["refresh-history-btn"].addEventListener("click", () => loadHistory({ announce: true }));
  }

  window.addEventListener("beforeunload", revokePreviewUrl);
}

document.addEventListener("DOMContentLoaded", async () => {
  cacheElements();
  wireEvents();
  await Promise.all([checkHealth(), loadHistory()]);
});
