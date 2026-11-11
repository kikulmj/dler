const toast = document.querySelector("#toast");

function showToast(message) {
  toast.textContent = message;
  toast.classList.add("is-visible");
  clearTimeout(showToast.timeout);
  showToast.timeout = setTimeout(() => {
    toast.classList.remove("is-visible");
  }, 2200);
}

document.querySelector("#copy-command").addEventListener("click", async () => {
  const command = './bin/run "https://example.com/video"';
  try {
    await navigator.clipboard.writeText(command);
    showToast("运行命令已复制。");
  } catch {
    showToast(command);
  }
});

const videos = Array.from(document.querySelectorAll(".demo-media video"));
videos.forEach((video) => {
  video.addEventListener("play", () => {
    videos.forEach((other) => {
      if (other !== video) other.pause();
    });
  });
});

const WEB_COMMANDS = [
  { value: "/url", description: "download URL using the configured quality" },
  { value: "/cookie", description: "set cookie file path or clear" },
  { value: "/output", description: "set download directory" },
  { value: "/import", description: "import multiple URLs from a text file" },
  { value: "/quality", description: "set download quality" },
  { value: "/queue", description: "select downloads; p play · s stop · d delete · r retry" },
  { value: "/clear", description: "clear finished queue items" },
  { value: "/doctor", description: "check dependencies and paths" },
  { value: "/help", description: "show command help" },
  { value: "/quit", description: "quit dler" },
];

const QUALITY_OPTIONS = [
  { value: "/quality video-best", description: "best video + audio" },
  { value: "/quality video-1080", description: "video up to 1080p" },
  { value: "/quality video-720", description: "video up to 720p" },
  { value: "/quality audio-best", description: "best audio only" },
  { value: "/quality audio-high", description: "high-quality audio only" },
];

const QUALITY_LABELS = {
  "video-best": "best video/audio",
  "video-1080": "video up to 1080p",
  "video-720": "video up to 720p",
  "audio-best": "audio only",
  "audio-high": "high-quality audio",
};

const webForm = document.querySelector("#web-tui-form");
const webInput = document.querySelector("#web-tui-input");
const webPalette = document.querySelector("#web-tui-palette");
const webContext = document.querySelector("#web-tui-context");
const webQueue = document.querySelector("#web-tui-queue");
const webEmpty = document.querySelector("#tui-empty");
const webCount = document.querySelector("#web-tui-count");
const tuiActivity = document.querySelector("#tui-activity");
const tuiSectionTitle = document.querySelector("#tui-section-title");
const tuiStatus = document.querySelector(".tui-status");
const tuiStatusMarker = document.querySelector("#tui-status-marker");
const tuiStatusMessage = document.querySelector("#tui-status-message");
const tuiInputLabel = document.querySelector("#tui-input-label");
const tuiFooterLeft = document.querySelector("#tui-footer-left");
const webCommandButtons = Array.from(document.querySelectorAll("[data-command]"));

const webDemo = {
  mode: "video-best",
  tasks: [],
  taskCounter: 0,
  queueMode: false,
  selected: 0,
  paused: false,
  timer: null,
  pendingTimers: [],
  history: [],
  historyIndex: 0,
  suggestions: [],
  suggestionIndex: 0,
};

function setStatus(message, kind = "info") {
  tuiStatus.className = `tui-status${kind === "info" ? "" : ` is-${kind}`}`;
  tuiStatusMarker.textContent =
    kind === "success" ? "✓" : kind === "warning" ? "!" : "•";
  tuiStatusMessage.textContent = message;
}

function shortenUrl(value, limit = 82) {
  if (value.length <= limit) return value;
  try {
    const parsed = new URL(value);
    const path = parsed.pathname === "/" ? "" : parsed.pathname;
    const compact = `${parsed.hostname}/…/${path.split("/").filter(Boolean).at(-1) || ""}`;
    return compact.slice(0, limit);
  } catch {
    return `${value.slice(0, limit - 1)}…`;
  }
}

function demoTitleFromUrl(value, index) {
  try {
    const parsed = new URL(value);
    const name = decodeURIComponent(parsed.pathname.split("/").filter(Boolean).at(-1) || "");
    const title = name
      .replace(/\.[a-z0-9]{2,5}$/i, "")
      .replace(/[-_]+/g, " ")
      .trim();
    return title || `Demo video ${String(index).padStart(2, "0")}`;
  } catch {
    return `Demo video ${String(index).padStart(2, "0")}`;
  }
}

function activeTaskCount() {
  return webDemo.tasks.filter((task) =>
    ["starting", "downloading", "paused"].includes(task.status),
  ).length;
}

function updateActivity() {
  const active = activeTaskCount();
  let state = active ? `${active} active` : "idle";
  if (webDemo.queueMode) state += "  [QUEUE]";
  tuiActivity.innerHTML = `<i>●</i> ${state}`;
}

function renderQueue() {
  const hasTasks = webDemo.tasks.length > 0;
  webEmpty.hidden = hasTasks;
  webQueue.hidden = !hasTasks;
  tuiSectionTitle.textContent = webDemo.queueMode ? "QUEUE" : "DOWNLOADS";
  const stats = `${webDemo.tasks.length} total · ${activeTaskCount()} active`;
  webCount.textContent = webDemo.queueMode
    ? `${stats} · selected ${Math.min(webDemo.tasks.length, webDemo.selected + 1)}`
    : stats;
  tuiFooterLeft.textContent = `out ~/Downloads · ${QUALITY_LABELS[webDemo.mode]}`;
  updateActivity();
  webQueue.replaceChildren();

  webDemo.tasks.forEach((task, index) => {
    const item = document.createElement("article");
    item.className = "tui-task";
    if (webDemo.queueMode && index === webDemo.selected) {
      item.classList.add("is-selected");
    }
    if (task.status === "completed") item.classList.add("is-complete");
    if (task.status === "error") item.classList.add("is-error");

    const row = document.createElement("div");
    row.className = "tui-task-row";
    const marker = document.createElement("span");
    marker.className = "tui-task-marker";
    marker.textContent =
      task.status === "completed"
        ? "✓"
        : task.status === "error"
          ? "✕"
          : task.status === "paused"
            ? "Ⅱ"
            : task.status === "queued"
              ? "○"
              : "↓";
    const title = document.createElement("span");
    title.className = "tui-task-title";
    title.textContent = task.title;
    const state = document.createElement("span");
    state.className = "tui-task-state";
    state.textContent =
      task.status === "completed"
        ? "done"
        : task.status === "error"
          ? "failed"
          : task.status === "paused"
            ? "paused"
            : task.status === "queued"
              ? "queued"
              : `${Math.round(task.progress)}%`;
    row.append(marker, title, state);

    const detail = document.createElement("div");
    detail.className = "tui-task-detail";
    const progress = document.createElement("span");
    progress.className = "tui-progress";
    progress.style.setProperty("--progress", `${task.progress}%`);
    progress.setAttribute("role", "progressbar");
    progress.setAttribute("aria-label", `${task.title} 模拟下载进度`);
    progress.setAttribute("aria-valuemin", "0");
    progress.setAttribute("aria-valuemax", "100");
    progress.setAttribute("aria-valuenow", String(Math.round(task.progress)));
    const meta = document.createElement("span");
    meta.className = "tui-task-meta";
    const size = task.size || "--";
    if (task.status === "completed") {
      meta.textContent = `completed · size ${size}`;
    } else if (task.status === "paused") {
      meta.textContent = "paused";
    } else if (task.status === "queued") {
      meta.textContent = "waiting";
    } else {
      meta.textContent = `${task.speed || "--"} · ETA ${task.eta || "--"} · size ${size}`;
    }
    detail.append(progress, meta);
    item.append(row, detail);
    webQueue.append(item);
  });

  updateActivity();
}

function advanceQueue() {
  if (webDemo.paused) return;

  webDemo.tasks.forEach((task) => {
    if (task.status !== "downloading") return;
    task.progress = Math.min(100, task.progress + 5 + Math.random() * 7);
    const remaining = Math.max(2, Math.round((100 - task.progress) * 1.8));
    task.speed = `${(1.1 + Math.random() * 4.8).toFixed(2)}MiB/s`;
    task.eta = `00:${String(remaining).padStart(2, "0")}`;
    if (task.progress >= 100) {
      task.progress = 100;
      task.status = "completed";
      task.eta = "";
      task.speed = "";
      setStatus(`Downloaded: ${task.title}`, "success");
    }
  });

  renderQueue();
  if (!webDemo.tasks.some((task) => task.status === "downloading")) {
    clearInterval(webDemo.timer);
    webDemo.timer = null;
  }
}

function ensureQueueTimer() {
  if (!webDemo.timer) webDemo.timer = setInterval(advanceQueue, 700);
}

function clearDemo() {
  webDemo.pendingTimers.forEach((timer) => clearTimeout(timer));
  webDemo.pendingTimers = [];
  clearInterval(webDemo.timer);
  webDemo.timer = null;
  webDemo.tasks = [];
  webDemo.taskCounter = 0;
  webDemo.queueMode = false;
  webDemo.selected = 0;
  webDemo.paused = false;
  webContext.textContent = "(none)";
  webContext.previousElementSibling.style.setProperty("color", "var(--tui-dim)");
  setStatus("Ready. Type a URL or /help. Use !cookie and !setup for editors.");
  renderQueue();
}

function queueDemoUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    setStatus("Invalid URL. Enter an http:// or https:// URL.", "warning");
    return;
  }
  if (!["http:", "https:"].includes(parsed.protocol)) {
    setStatus("Unsupported URL protocol.", "warning");
    return;
  }

  webDemo.queueMode = false;
  webContext.textContent = shortenUrl(rawUrl);
  webContext.style.color = "var(--tui-text)";
  setStatus(`Loading metadata: ${shortenUrl(rawUrl, 55)}`);
  const pending = setTimeout(() => {
    webDemo.taskCounter += 1;
    const task = {
      id: webDemo.taskCounter,
      title: demoTitleFromUrl(rawUrl, webDemo.taskCounter),
      url: rawUrl,
      mode: webDemo.mode,
      progress: 0,
      speed: "",
      eta: "",
      size: `${(96 + webDemo.taskCounter * 37.25).toFixed(2)}MiB`,
      status: "queued",
    };
    webDemo.tasks.push(task);
    setStatus(`Loaded metadata: ${task.title}`, "success");
    renderQueue();
    const start = setTimeout(() => {
      task.status = "downloading";
      task.progress = 3;
      task.speed = "1.82MiB/s";
      task.eta = "02:14";
      setStatus(`Started download: ${task.title}`, "success");
      renderQueue();
      ensureQueueTimer();
    }, 480);
    webDemo.pendingTimers.push(start);
  }, 520);
  webDemo.pendingTimers.push(pending);
}

function setQuality(mode) {
  if (!Object.hasOwn(QUALITY_LABELS, mode)) {
    setStatus(`Unknown quality: ${mode}`, "warning");
    return;
  }
  webDemo.mode = mode;
  renderQueue();
  setStatus(`Quality set: ${QUALITY_LABELS[mode]}`, "success");
}

function enterQueueMode() {
  if (webDemo.tasks.length === 0) {
    setStatus("No downloads to select.");
    return;
  }
  webDemo.queueMode = true;
  webDemo.selected = Math.max(0, Math.min(webDemo.selected, webDemo.tasks.length - 1));
  renderQueue();
  setStatus("Queue mode · ↑↓ select · p play · s stop · d delete · r retry · Esc back");
}

function handleQueueKey(key) {
  const task = webDemo.tasks[webDemo.selected];
  if (!task) return false;
  if (key === "ArrowDown" || key === "ArrowUp") {
    const delta = key === "ArrowDown" ? 1 : -1;
    webDemo.selected =
      (webDemo.selected + delta + webDemo.tasks.length) % webDemo.tasks.length;
    renderQueue();
    return true;
  }
  if (key === "Escape") {
    webDemo.queueMode = false;
    renderQueue();
    setStatus("Ready. Type a URL or /help. Use !cookie and !setup for editors.");
    return true;
  }
  if (key === "s") {
    task.status = "paused";
    webDemo.paused = true;
    renderQueue();
    setStatus(`Paused: ${task.title}`);
    return true;
  }
  if (key === "r") {
    task.status = "downloading";
    task.progress = Math.min(task.progress, 96);
    webDemo.paused = false;
    renderQueue();
    ensureQueueTimer();
    setStatus(`Retrying: ${task.title}`, "success");
    return true;
  }
  if (key === "d") {
    webDemo.tasks.splice(webDemo.selected, 1);
    webDemo.selected = Math.max(0, Math.min(webDemo.selected, webDemo.tasks.length - 1));
    renderQueue();
    setStatus(`Deleted: ${task.title}`);
    return true;
  }
  if (key === "p") {
    setStatus(`Playing preview: ${task.title}`, "success");
    return true;
  }
  return false;
}

function runCommand(rawCommand) {
  const command = rawCommand.trim();
  if (!command) return;
  webDemo.history.push(command);
  webDemo.historyIndex = webDemo.history.length;
  const [name, ...parts] = command.split(/\s+/);
  const lowerName = name.toLowerCase();
  const argument = parts.join(" ").trim();

  if (/^https?:\/\//i.test(command)) {
    queueDemoUrl(command);
  } else if (lowerName === "/url") {
    if (!argument) setStatus("Usage: /url URL", "warning");
    else queueDemoUrl(argument);
  } else if (lowerName === "/quality") {
    if (argument) setQuality(argument);
    else {
      webInput.value = "/quality ";
      updatePalette();
      return;
    }
  } else if (lowerName === "/queue") {
    enterQueueMode();
  } else if (lowerName === "/clear") {
    clearDemo();
  } else if (lowerName === "/help") {
    setStatus("/quality · /import · /output · /cookie · /queue · /clear · /doctor");
  } else if (lowerName === "/doctor") {
    setStatus("Dependencies OK in the local dler: Python 3.11+, yt-dlp, mpv, ffmpeg.", "success");
  } else if (lowerName === "/cookie") {
    setStatus(argument ? `Cookie path set: ${argument}` : "Cookie source: auto · chromium browser", "success");
  } else if (lowerName === "/output") {
    setStatus(argument ? `Output set: ${argument}` : "Output: ~/Downloads", "success");
  } else if (lowerName === "/import") {
    setStatus(argument ? `Imported URL list: ${argument}` : "Usage: /import FILE", "success");
  } else if (lowerName === "/quit") {
    setStatus("The local dler would exit here.");
  } else if (lowerName === "!setup" || lowerName === "!cookie") {
    setStatus(`${name} editor is available in the local dler.`);
  } else {
    setStatus(`Command not found: ${command}`, "warning");
  }

  webInput.value = "";
  hidePalette();
  updateInputLabel();
}

function commandSuggestions(value) {
  const query = value.trim().toLowerCase();
  if (query.startsWith("/quality ")) {
    return QUALITY_OPTIONS.filter((item) =>
      item.value.toLowerCase().startsWith(query),
    );
  }
  if (!query.startsWith("/")) return [];
  return WEB_COMMANDS.filter((item) =>
    item.value.toLowerCase().startsWith(query),
  );
}

function selectSuggestion(index) {
  webDemo.suggestionIndex = index;
  webPalette.querySelectorAll('[role="option"]').forEach((option, optionIndex) => {
    const selected = index === optionIndex;
    option.setAttribute("aria-selected", String(selected));
    if (selected) webInput.setAttribute("aria-activedescendant", option.id);
  });
}

function hidePalette() {
  webDemo.suggestions = [];
  webPalette.hidden = true;
  webPalette.replaceChildren();
  webInput.setAttribute("aria-expanded", "false");
  webInput.removeAttribute("aria-activedescendant");
}

function updatePalette() {
  webDemo.suggestions = commandSuggestions(webInput.value);
  if (webDemo.suggestions.length === 0) {
    hidePalette();
    return;
  }

  webPalette.replaceChildren();
  webDemo.suggestions.forEach((suggestion, index) => {
    const option = document.createElement("button");
    option.type = "button";
    option.id = `web-command-${index}`;
    option.className = "command-suggestion";
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    const command = document.createElement("code");
    command.textContent = suggestion.value;
    const description = document.createElement("span");
    description.textContent = suggestion.description;
    option.append(command, description);
    option.addEventListener("click", () => {
      webInput.value = suggestion.value;
      webInput.focus();
      updatePalette();
      updateInputLabel();
    });
    webPalette.append(option);
  });
  webPalette.hidden = false;
  webInput.setAttribute("aria-expanded", "true");
  selectSuggestion(0);
}

function updateInputLabel() {
  tuiInputLabel.textContent = webInput.value.startsWith("/")
    ? "COMMAND"
    : webInput.value.startsWith("!")
      ? "ACTION"
      : "URL";
}

webForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const value = webInput.value.trim();
  if (!webPalette.hidden && webDemo.suggestions.length > 0) {
    const selected = webDemo.suggestions[webDemo.suggestionIndex];
    if (selected && value !== selected.value) {
      webInput.value = selected.value;
      updatePalette();
      updateInputLabel();
      return;
    }
  }
  runCommand(value);
});

webInput.addEventListener("input", () => {
  updateInputLabel();
  updatePalette();
});

webInput.addEventListener("keydown", (event) => {
  if (!webPalette.hidden && webDemo.suggestions.length > 0) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      selectSuggestion(
        (webDemo.suggestionIndex + delta + webDemo.suggestions.length) %
          webDemo.suggestions.length,
      );
      return;
    }
    if (event.key === "Tab") {
      event.preventDefault();
      const selected = webDemo.suggestions[webDemo.suggestionIndex];
      if (selected) {
        webInput.value = selected.value;
        updateInputLabel();
        updatePalette();
      }
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      hidePalette();
      return;
    }
  }

  if (webDemo.queueMode && !webInput.value && handleQueueKey(event.key)) {
    event.preventDefault();
    return;
  }

  if (!webPalette.hidden) return;
  if (event.key === "ArrowUp" && webDemo.history.length > 0) {
    event.preventDefault();
    webDemo.historyIndex = Math.max(0, webDemo.historyIndex - 1);
    webInput.value = webDemo.history[webDemo.historyIndex];
    updateInputLabel();
  } else if (event.key === "ArrowDown" && webDemo.history.length > 0) {
    event.preventDefault();
    webDemo.historyIndex = Math.min(webDemo.history.length, webDemo.historyIndex + 1);
    webInput.value = webDemo.history[webDemo.historyIndex] || "";
    updateInputLabel();
  }
});

webCommandButtons.forEach((button) => {
  button.addEventListener("click", () => {
    webInput.value = button.dataset.command;
    webInput.focus();
    updateInputLabel();
    updatePalette();
  });
});

renderQueue();
