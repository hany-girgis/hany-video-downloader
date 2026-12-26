"use strict";

const form = document.querySelector("#download-form");
const urlInput = document.querySelector("#video-urls");
const pasteButton = document.querySelector("#paste-link");
const downloadButton = document.querySelector("#download");
const folderButton = document.querySelector("#open-folder");
const retryButton = document.querySelector("#retry-status");
const notice = document.querySelector("#notice");
const connection = document.querySelector("#connection");
const activeList = document.querySelector("#active-list");
const activeHeading = document.querySelector("#active-heading");
const historyList = document.querySelector("#history-list");
const rowTemplate = document.querySelector("#job-row");
const announcement = document.querySelector("#job-announcement");
const confirmation = document.querySelector("#confirmation");
const confirmationText = document.querySelector("#confirmation-text");
const rejections = document.querySelector("#rejections");
const rejectedLinks = document.querySelector("#rejected-links");
const sources = document.querySelector(".sources");
const additionalSources = document.querySelector("#additional-sources");
const localDestination = document.querySelector("#local-destination");
const onlineDestination = document.querySelector("#online-destination");
const onlinePrivacy = document.querySelector("#online-privacy");

const activeStates = new Set(["queued", "checking", "downloading", "merging", "cancelling"]);
const stateLabels = {
  queued: "Queued",
  checking: "Checking link",
  downloading: "Downloading",
  merging: "Finishing download",
  done: "Ready to save",
  cancelled: "Cancelled",
  error: "Download failed",
  cancelling: "Cancelling",
  expired: "File expired",
};
const platformIcons = {
  youtube: "youtube",
  facebook: "facebook",
  tiktok: "tiktok",
  instagram: "instagram",
  vimeo: "vimeo",
  x: "x",
  twitter: "x",
  dailymotion: "dailymotion",
  twitch: "twitch",
  reddit: "reddit",
  streamable: "streamable",
  pinterest: "pinterest",
  google: "google",
};

const rows = new Map();
const uncertainRequests = new Map();
let sourceNames = [];
let queue = [];
let online = null;
let statusAvailable = false;
let statusController = null;
let pollTimer;
let mutationPending = false;
let pendingBatch = null;
let lastAccepted = 0;

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function showNotice(message, error = false) {
  notice.textContent = message;
  notice.classList.toggle("error", error);
}

async function request(path, body, controller = new AbortController()) {
  const timeout = setTimeout(() => controller.abort(), body ? 30000 : 10000);
  const isPost = body !== undefined;
  try {
    const response = await fetch(path, {
      method: isPost ? "POST" : "GET",
      headers: isPost ? {
        "Content-Type": "application/json",
        "X-VideoDrop": "1",
      } : undefined,
      body: isPost ? JSON.stringify(body) : undefined,
      cache: "no-store",
      signal: controller.signal,
    });
    const result = await response.json();
    if (!response.ok) {
      throw new ApiError(result?.error || "The request could not be completed.", response.status);
    }
    return result;
  } finally {
    clearTimeout(timeout);
  }
}

function platformIcon(platform) {
  if (/^google ?drive$/i.test(platform)) return "drive";
  const name = platform.toLowerCase().split(/\s|\(/u)[0];
  return Object.hasOwn(platformIcons, name) ? platformIcons[name] : "video";
}

function renderSources(names) {
  const extras = names.filter((name) => !["youtube", "facebook", "tiktok", "instagram"].includes(name.toLowerCase()));
  if (extras.join("\n") === sourceNames.join("\n")) return;
  sourceNames = extras;
  const items = extras.map((name) => {
    const item = document.createElement("li");
    const icon = rowTemplate.content.querySelector(".source-icon svg").cloneNode(true);
    icon.setAttribute("width", "17");
    icon.setAttribute("height", "17");
    icon.querySelector("use").setAttribute("href", "#" + platformIcon(name));
    item.append(icon, name);
    return item;
  });
  additionalSources.replaceChildren(...items);
}

function renderControls() {
  downloadButton.disabled = !statusAvailable || mutationPending || !urlInput.value.trim();
  for (const row of rows.values()) {
    row.cancel.disabled = !statusAvailable || mutationPending;
  }
}

function editedValue(previous, current, spans) {
  if (previous === current) return;

  // Keep the submitted spans that survived this edit with their token boundaries intact.
  let start = 0;
  while (start < previous.length && start < current.length && previous[start] === current[start]) {
    start++;
  }
  let previousEnd = previous.length;
  let currentEnd = current.length;
  while (previousEnd > start && currentEnd > start && previous[previousEnd - 1] === current[currentEnd - 1]) {
    previousEnd--;
    currentEnd--;
  }
  const shift = currentEnd - previousEnd;
  for (const span of spans) {
    if (span.edited) continue;
    if (span.start >= previousEnd) {
      span.start += shift;
      span.end += shift;
    } else if (span.end > start) {
      span.edited = true;
    }
    if ((span.start > 0 && /\S/u.test(current[span.start - 1])) || /\S/u.test(current[span.end] || "")) {
      span.edited = true;
    }
  }
}

function onInput() {
  if (!pendingBatch) {
    rejections.hidden = true;
  }
  if (pendingBatch) {
    const current = urlInput.value;
    editedValue(pendingBatch.current, current, pendingBatch.spans);
    pendingBatch.current = current;
  }
  renderControls();
}

function removeAccepted(batch, rejected) {
  onInput();
  const rejectedCounts = new Map();
  for (const { url } of rejected) {
    rejectedCounts.set(url, (rejectedCounts.get(url) || 0) + 1);
  }
  const acceptedSpans = [];
  // The API rejects later duplicates. Match those against the last equal input first.
  for (const span of [...batch.spans].reverse()) {
    const rejectedCount = rejectedCounts.get(span.url) || 0;
    if (rejectedCount) {
      rejectedCounts.set(span.url, rejectedCount - 1);
    } else if (!span.edited) {
      acceptedSpans.push(span);
    }
  }
  if ([...rejectedCounts.values()].some(Boolean)) return;
  for (const { start, end } of acceptedSpans) {
    const before = urlInput.value.slice(0, start).trimEnd().length;
    // Remove the separator on one side so accepted links don't leave empty lines.
    const next = before === 0
      ? urlInput.value.length - urlInput.value.slice(end).trimStart().length
      : end;
    urlInput.setRangeText("", before, next, "preserve");
  }
}

function createRow(id) {
  const element = rowTemplate.content.firstElementChild.cloneNode(true);
  const row = {
    element,
    icon: element.querySelector(".source-icon use"),
    title: element.querySelector(".file"),
    status: element.querySelector(".status"),
    error: element.querySelector(".job-error"),
    progress: element.querySelector(".progress"),
    cancel: element.querySelector(".cancel"),
    link: element.querySelector(".file-link"),
    saved: element.querySelector(".local-saved"),
    actionError: "",
  };
  row.cancel.addEventListener("click", () => void cancelDownload(id, row));
  return row;
}

function renderRow(row, job) {
  const title = job.title || job.filename || job.label || "Video";
  const platform = job.platform || "";
  const progress = Number.isFinite(job.progress) && job.progress >= 0 && job.progress <= 100
    ? job.progress
    : null;
  const downloading = job.state === "downloading";
  const finished = job.state === "done";
  const expires = Number.isFinite(job.expires) ? job.expires : null;
  const fileAvailable = finished && (expires === null || expires > Date.now() / 1000);
  const extension = job.filename?.match(/\.([^.]+)$/u)?.[1].toUpperCase();
  let state = stateLabels[job.state] || "";
  if (downloading && progress !== null) state = `${Math.floor(progress * 10) / 10}%`;
  if (finished && !online) state = "";
  if (finished && online && !fileAvailable) state = stateLabels.expired;

  row.icon.setAttribute("href", "#" + platformIcon(platform));
  row.title.textContent = title;
  row.status.textContent = [
    platform,
    job.quality,
    state,
    downloading ? job.speed : "",
    finished ? extension : "",
  ].filter(Boolean).join(" / ");
  row.error.textContent = job.error || row.actionError || (job.state === "error" ? "Check the video link and try again." : "");
  row.error.hidden = !row.error.textContent;
  row.progress.hidden = !downloading || progress === null;
  if (!row.progress.hidden) {
    row.progress.value = progress;
    row.progress.setAttribute("aria-label", `Progress for ${title}`);
  }
  row.cancel.hidden = !activeStates.has(job.state) || job.state === "cancelling";
  row.cancel.setAttribute("aria-label", `Cancel ${title}`);
  row.saved.hidden = online || !finished;
  row.link.hidden = !online || !fileAvailable;
  if (!row.link.hidden) {
    row.link.href = "api/file/" + encodeURIComponent(job.id);
    row.link.setAttribute("aria-label", `Save ${title}`);
  } else {
    row.link.removeAttribute("href");
  }
}

function renderQueue() {
  const presentIds = new Set(queue.map(({ id }) => id));
  for (const [id, row] of rows) {
    if (presentIds.has(id)) continue;
    row.element.remove();
    rows.delete(id);
  }

  let activePosition = activeList.firstElementChild;
  let historyPosition = historyList.firstElementChild;
  let activeCount = 0;
  const transitions = [];
  for (const job of queue) {
    const active = activeStates.has(job.state);
    let row = rows.get(job.id);
    if (!row) {
      row = createRow(job.id);
      rows.set(job.id, row);
    }
    if (row.state && row.state !== job.state && !active) {
      transitions.push(`${job.title || "Video"}: ${stateLabels[job.state]}.`);
    }
    row.state = job.state;
    if (!active) row.actionError = "";
    renderRow(row, job);

    const list = active ? activeList : historyList;
    const position = active ? activePosition : historyPosition;
    if (position !== row.element) list.insertBefore(row.element, position);
    if (active) {
      activeCount++;
      activePosition = row.element.nextElementSibling;
    } else {
      historyPosition = row.element.nextElementSibling;
    }
  }
  if (lastAccepted) renderConfirmation(lastAccepted);
  activeHeading.textContent = `In progress (${activeCount})`;
  activeList.parentElement.hidden = activeCount === 0;
  historyList.parentElement.hidden = !historyList.firstElementChild;
  if (transitions.length) announcement.textContent = transitions.join(" ");
  renderControls();
}

function applyStatus(result) {
  if (!result || typeof result.online !== "boolean" || !Array.isArray(result.jobs) || !Array.isArray(result.sources)) {
    throw new Error("VideoDrop returned an unexpected status.");
  }
  online = result.online;
  queue = result.jobs;
  statusAvailable = true;
  connection.textContent = "";
  retryButton.hidden = true;
  folderButton.hidden = online;
  localDestination.hidden = online;
  onlineDestination.hidden = !online;
  onlinePrivacy.hidden = !online;
  renderSources(result.sources);
  renderQueue();
}

function schedulePoll(delay = queue.some((job) => activeStates.has(job.state)) ? 850 : 5000) {
  clearTimeout(pollTimer);
  if (!mutationPending) pollTimer = setTimeout(refreshStatus, delay);
}

async function refreshStatus() {
  if (statusController || mutationPending) return;
  clearTimeout(pollTimer);
  const controller = new AbortController();
  statusController = controller;
  retryButton.disabled = true;
  let retryDelay;

  try {
    const result = await request("api/status", undefined, controller);
    if (statusController === controller) applyStatus(result);
  } catch {
    if (statusController !== controller) return;
    statusAvailable = false;
    retryDelay = 2500;
    connection.textContent = "Couldn’t connect to VideoDrop. Reconnecting…";
    retryButton.hidden = false;
    renderControls();
  } finally {
    if (statusController === controller) {
      statusController = null;
      retryButton.disabled = false;
      schedulePoll(retryDelay);
    }
  }
}

async function changeQueue(path, body, onSuccess, onFailure) {
  mutationPending = true;
  clearTimeout(pollTimer);
  statusController?.abort();
  statusController = null;
  retryButton.disabled = false;
  renderControls();

  let recoverStatus = false;
  try {
    const result = await request(path, body);
    applyStatus(result);
    onSuccess(result);
  } catch (error) {
    onFailure(error);
    recoverStatus = true;
  } finally {
    mutationPending = false;
    renderControls();
    if (recoverStatus) {
      void refreshStatus();
    } else {
      schedulePoll();
    }
  }
}

function renderConfirmation(accepted) {
  confirmation.hidden = !accepted;
  if (accepted) {
    const queued = queue.filter((job) => job.state === "queued").length;
    const running = queue.filter((job) => activeStates.has(job.state) && job.state !== "queued").length;
    const activity = [running && `${running} active`, queued && `${queued} queued`].filter(Boolean).join(", ");
    confirmationText.textContent = `${accepted} ${accepted === 1 ? "link" : "links"} added${activity ? " / " + activity : ""}`;
    confirmation.hidden = false;
  }
}

function showBatchResult(accepted, rejected) {
  lastAccepted = accepted;
  renderConfirmation(accepted);
  rejectedLinks.replaceChildren(...rejected.map(({ url, error }) => {
    const item = document.createElement("li");
    item.textContent = `${url} — ${error}`;
    return item;
  }));
  rejections.hidden = rejected.length === 0;
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (downloadButton.disabled) return;
  const original = urlInput.value;
  const spans = [...original.matchAll(/\S+/gu)].map(({ 0: url, index }) => ({
    url,
    start: index,
    end: index + url.length,
  }));
  const urls = spans.map(({ url }) => url);
  const key = JSON.stringify(urls);
  const requestId = uncertainRequests.get(key) || crypto.randomUUID();
  pendingBatch = { original, current: original, spans };
  showNotice("");

  void changeQueue("api/download", { urls, requestId }, (result) => {
    if (!Array.isArray(result.rejected) || !Number.isInteger(result.accepted)
      || result.accepted < 0 || result.accepted + result.rejected.length !== spans.length) {
      throw new Error("VideoDrop returned an unexpected submission result.");
    }
    removeAccepted(pendingBatch, result.rejected);
    pendingBatch = null;
    uncertainRequests.delete(key);
    showBatchResult(result.accepted, result.rejected);
  }, (error) => {
    pendingBatch = null;
    if (!(error instanceof ApiError) || error.status >= 500 || error.status === 408) {
      uncertainRequests.set(key, requestId);
      showNotice("Couldn’t confirm the submission. Try the same links again.", true);
    } else {
      uncertainRequests.delete(key);
      showNotice(error.message, true);
    }
  });
});

async function cancelDownload(id, row) {
  if (!statusAvailable || mutationPending || row.cancel.hidden) return;
  row.actionError = "";
  await changeQueue("api/cancel", { id }, () => {}, (error) => {
    row.actionError = error instanceof ApiError ? error.message : "Couldn’t confirm cancellation. Try again.";
    renderQueue();
  });
}

pasteButton.addEventListener("click", async () => {
  pasteButton.disabled = true;
  try {
    const text = (await navigator.clipboard.readText()).trim();
    if (text) {
      const old = urlInput.value;
      urlInput.value = old && !/\s$/u.test(old) ? `${old}\n${text}` : old + text;
      onInput();
      showNotice("");
    } else {
      showNotice("The clipboard is empty. Copy a video link, then paste it here.");
    }
  } catch {
    showNotice("Use your device’s Paste command in the video links field.");
  } finally {
    pasteButton.disabled = false;
    urlInput.focus();
  }
});

urlInput.addEventListener("input", onInput);
retryButton.addEventListener("click", refreshStatus);
window.addEventListener("focus", refreshStatus);
window.addEventListener("online", refreshStatus);

sources.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && sources.open) {
    sources.open = false;
    sources.querySelector("summary").focus();
  }
});
document.addEventListener("click", (event) => {
  if (sources.open && !sources.contains(event.target)) sources.open = false;
});

folderButton.addEventListener("click", async () => {
  folderButton.disabled = true;
  try {
    await request("api/folder", {});
    showNotice("Opened Downloads\\VideoDrop.");
  } catch (error) {
    showNotice(error instanceof ApiError ? error.message : "Couldn’t open the download folder. Try again.", true);
  } finally {
    folderButton.disabled = false;
  }
});

renderSources(["TikTok", "Instagram", "Vimeo", "X", "Dailymotion", "Streamable", "Google video shares"]);
void refreshStatus();
