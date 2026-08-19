// Client-side enhancements for browse, shortlist, detail, tools and HEI pages.

function icon(name, size = 20, cls = "") {
  const clsAttr = cls ? ` class="${cls}"` : "";
  return `<i data-lucide="${name}" data-lucide-size="${size}"${clsAttr} aria-hidden="true"></i>`;
}

function refreshIcons() {
  if (window.lucide && typeof window.lucide.createIcons === "function") {
    window.lucide.createIcons();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  refreshIcons();

  const input = document.querySelector('.hero-search input[name="search"]');
  if (input) input.focus();

  document.querySelectorAll(".star-btn").forEach((btn) => {
    btn.addEventListener("click", handleStarClick);
  });

  document.querySelectorAll(".shortlist-comment").forEach((textarea) => {
    let debounceTimer;
    textarea.addEventListener("input", () => {
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(() => saveComment(textarea), 800);
    });
    textarea.addEventListener("blur", () => saveComment(textarea));
  });

  const saveNotesBtn = document.getElementById("save-notes-btn");
  if (saveNotesBtn) {
    saveNotesBtn.addEventListener("click", () => {
      const textarea = document.getElementById("studentship-notes");
      if (textarea) saveComment(textarea);
    });
  }

  document.querySelectorAll("[data-job-command]").forEach((btn) => {
    btn.addEventListener("click", handleJobClick);
  });

  const scrapeSelectedBtn = document.getElementById("scrape-selected-btn");
  if (scrapeSelectedBtn) scrapeSelectedBtn.addEventListener("click", handleScrapeSelectedClick);

  const saveAutoRefreshBtn = document.getElementById("save-auto-refresh-btn");
  if (saveAutoRefreshBtn) saveAutoRefreshBtn.addEventListener("click", handleSaveAutoRefreshClick);

  const heiForm = document.getElementById("add-hei-form");
  if (heiForm) heiForm.addEventListener("submit", handleHeiSubmit);

  const jobStatus = document.getElementById("job-status");
  if (jobStatus) {
    const close = jobStatus.querySelector(".close");
    if (close) close.addEventListener("click", () => hideJobStatus());
  }

  if (document.getElementById("job-status-panel")) {
    refreshJobList();
  }

  document.querySelectorAll("[data-combo]").forEach(initCombo);

  addSpinnerStyles();
});

// ---- Searchable combobox (university / HEI filter) ------------------------

function initCombo(combo) {
  const input = combo.querySelector(".combo-input");
  const hidden = combo.querySelector('input[type="hidden"]');
  const list = combo.querySelector(".combo-list");
  const options = Array.from(list.querySelectorAll(".combo-option"));
  let activeIndex = -1;

  function visibleOptions() {
    return options.filter((o) => !o.hidden);
  }

  function filter(query) {
    const q = query.trim().toLowerCase();
    options.forEach((o) => {
      o.hidden = q !== "" && !o.textContent.toLowerCase().includes(q);
    });
  }

  function setActive(i) {
    const vis = visibleOptions();
    options.forEach((o) => o.classList.remove("active"));
    if (vis.length === 0) { activeIndex = -1; return; }
    activeIndex = (i + vis.length) % vis.length;
    const el = vis[activeIndex];
    el.classList.add("active");
    el.scrollIntoView({ block: "nearest" });
  }

  function open() {
    filter(input.value);
    list.hidden = false;
    setActive(0);
  }

  function close() {
    list.hidden = true;
    activeIndex = -1;
    options.forEach((o) => o.classList.remove("active"));
  }

  function selectOption(opt) {
    hidden.value = opt.dataset.value || "";
    input.value = opt.dataset.value || "";
    close();
  }

  input.addEventListener("focus", open);
  input.addEventListener("input", () => {
    // Clear the committed value while typing; only a pick re-sets it.
    hidden.value = "";
    filter(input.value);
    list.hidden = false;
    setActive(0);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (list.hidden) open();
      else setActive(activeIndex + 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (!list.hidden) setActive(activeIndex - 1);
    } else if (e.key === "Enter") {
      if (list.hidden) return;
      e.preventDefault();
      const vis = visibleOptions();
      const pick = (activeIndex >= 0 && vis[activeIndex]) || (vis.length === 1 ? vis[0] : null);
      if (pick) selectOption(pick);
      else close();
    } else if (e.key === "Escape") {
      e.preventDefault();
      close();
    }
  });
  // mousedown (not click) so the input hasn't blurred away before we read it.
  options.forEach((o) => o.addEventListener("mousedown", (e) => {
    e.preventDefault();
    selectOption(o);
  }));
  input.addEventListener("blur", close);
}

async function handleStarClick(event) {
  const btn = event.currentTarget;
  const id = btn.dataset.studentshipId;
  if (!id) return;
  const willStar = !btn.classList.contains("starred");
  setStarVisual(btn, willStar);
  animateStar(btn);
  try {
    await postShortlist(id, { starred: willStar });
  } catch (err) {
    setStarVisual(btn, !willStar);
    window.alert("Could not update shortlist.");
  }
}

function setStarVisual(btn, starred) {
  btn.classList.toggle("starred", starred);
  btn.textContent = starred ? "★" : "☆";
  btn.setAttribute("aria-pressed", String(starred));
  btn.setAttribute("aria-label", starred ? "Remove from shortlist" : "Add to shortlist");
}

function animateStar(btn) {
  btn.animate([
    { transform: "scale(1)" },
    { transform: "scale(1.35)" },
    { transform: "scale(1)" },
  ], { duration: 250, easing: "ease-out" });
}

async function saveComment(textarea) {
  const id = textarea.dataset.studentshipId;
  if (!id) return;
  const status = textarea.closest("[data-studentship-id]")?.querySelector(".comment-status")
    || textarea.parentElement.querySelector(".comment-status");
  try {
    await postShortlist(id, { comment: textarea.value });
    if (status) {
      status.innerHTML = `${icon("check", 16)} Saved`;
      status.className = "comment-status saved";
      refreshIcons();
      setTimeout(() => { status.textContent = ""; status.className = "comment-status muted"; }, 2000);
    }
  } catch (err) {
    if (status) {
      status.textContent = "Save failed";
      status.className = "comment-status error";
    }
  }
}

async function postShortlist(id, body) {
  const response = await fetch(`/api/studentship/${id}/shortlist`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

// ---- Job controls ----------------------------------------------------------

async function handleJobClick(event) {
  const btn = event.currentTarget;
  const command = btn.dataset.jobCommand;
  if (!command || btn.disabled) return;
  setJobButtonsDisabled(true);
  setButtonLoading(btn, true);
  showJobStatus(`${icon("loader-2", 18, "spinner")} Starting ${command}…`, "pending");
  try {
    const res = await fetch(`/api/jobs/${command}`, { method: "POST" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    pollJob(data.job_id, btn);
  } catch (err) {
    showJobStatus(`${icon("alert-circle", 20)} Failed to start ${command}: ${err.message}`, "error");
    setJobButtonsDisabled(false);
    setButtonLoading(btn, false);
  }
}

async function handleScrapeSelectedClick(event) {
  const btn = event.currentTarget;
  const form = document.getElementById("scrape-sources-form");
  const checkboxes = form ? form.querySelectorAll('input[name="source"]:checked') : [];
  const sources = Array.from(checkboxes).map((cb) => cb.value);
  if (sources.length === 0) {
    showJobStatus(`${icon("alert-circle", 20)} Select at least one source to scrape.`, "error");
    return;
  }
  setJobButtonsDisabled(true);
  setButtonLoading(btn, true);
  showJobStatus(`${icon("loader-2", 18, "spinner")} Starting scrape for ${sources.length} source(s)…`, "pending");
  try {
    const res = await fetch("/api/jobs/scrape-sources", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sources, refresh: false }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    const data = await res.json();
    pollJob(data.job_id, btn);
  } catch (err) {
    showJobStatus(`${icon("alert-circle", 20)} Failed to start scrape: ${err.message}`, "error");
    setJobButtonsDisabled(false);
    setButtonLoading(btn, false);
  }
}

async function handleSaveAutoRefreshClick(event) {
  const btn = event.currentTarget;
  const form = document.getElementById("auto-refresh-form");
  const status = document.getElementById("auto-refresh-status");
  if (!form || !status) return;

  const enabledRadio = form.querySelector('input[name="auto_refresh_enabled"]:checked');
  const daysInput = form.querySelector('input[name="auto_refresh_days"]');
  const enabled = enabledRadio ? enabledRadio.value === "true" : true;
  const days = daysInput ? parseInt(daysInput.value, 10) : 7;

  if (!Number.isFinite(days) || days < 1 || days > 365) {
    status.textContent = "Days must be between 1 and 365";
    status.className = "form-status error";
    return;
  }

  setButtonLoading(btn, true);
  try {
    const res = await fetch("/api/settings/auto-refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled, days }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    status.innerHTML = `${icon("check", 16)} Saved`;
    status.className = "form-status success";
    refreshIcons();
    setTimeout(() => { status.textContent = ""; status.className = "form-status"; }, 2500);
  } catch (err) {
    status.textContent = `Save failed: ${err.message}`;
    status.className = "form-status error";
  } finally {
    setButtonLoading(btn, false);
  }
}

function pollJob(jobId, btn) {
  const interval = setInterval(async () => {
    try {
      const res = await fetch(`/api/jobs/${jobId}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const job = await res.json();
      await refreshJobList();
      if (job.status === "done") {
        clearInterval(interval);
        showJobStatus(`${icon("check", 20)} ${job.message} Reloading…`, "success");
        setTimeout(() => window.location.reload(), 2000);
      } else if (job.status === "failed") {
        clearInterval(interval);
        showJobStatus(`${icon("alert-circle", 20)} ${job.message}`, "error");
        setJobButtonsDisabled(false);
        setButtonLoading(btn, false);
      } else {
        const phase = job.progress && job.progress.phase ? job.progress.phase : "running";
        const detail = job.progress && job.progress.detail ? `: ${job.progress.detail}` : "";
        const label = `${job.command} — ${phase}${detail}`;
        showJobStatus(`${icon("loader-2", 18, "spinner")} ${label}`, "pending");
      }
    } catch (err) {
      clearInterval(interval);
      showJobStatus(`${icon("alert-circle", 20)} Error polling job: ${err.message}`, "error");
      setJobButtonsDisabled(false);
      setButtonLoading(btn, false);
    }
  }, 2000);
}

async function refreshJobList() {
  const tbody = document.getElementById("job-list-body");
  const live = document.getElementById("job-status-live");
  if (!tbody) return;
  try {
    const res = await fetch("/api/jobs");
    if (!res.ok) return;
    const jobs = await res.json();
    const hasRunning = jobs.some((job) => job.status === "pending" || job.status === "running");
    if (live) live.hidden = !hasRunning;
    if (jobs.length === 0) {
      tbody.innerHTML = `
        <tr id="no-jobs-row">
          <td colspan="5" class="empty-cell">No scrapes started yet this session.</td>
        </tr>`;
      if (live) live.hidden = true;
      return;
    }
    tbody.innerHTML = jobs.map((job) => {
      const phase = job.progress && job.progress.phase ? job.progress.phase : "—";
      const detail = job.progress && job.progress.detail ? job.progress.detail : "";
      return `
      <tr data-job-id="${job.id}" data-job-status="${job.status}">
        <td data-label="Command">${job.command}</td>
        <td data-label="Status"><span class="status-badge status-${job.status}">${job.status}</span></td>
        <td data-label="Progress"><span class="progress-text">${phase}</span>${detail ? ` — ${detail}` : ""}</td>
        <td data-label="Started">${job.started_at || "—"}</td>
        <td data-label="Finished">${job.finished_at || "—"}</td>
      </tr>
    `}).join("");
  } catch (err) {
    // Silent fail; the panel will keep its server-rendered content.
  }
}

function showJobStatus(message, kind) {
  const box = document.getElementById("job-status");
  if (!box) return;
  box.innerHTML = `${message}<span class="close" aria-label="Dismiss" role="button" tabindex="0">${icon("x", 16)}</span>`;
  box.className = `job-status ${kind}`;
  box.hidden = false;
  refreshIcons();
  const closeBtn = box.querySelector(".close");
  if (closeBtn) {
    closeBtn.addEventListener("click", () => hideJobStatus());
    closeBtn.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") hideJobStatus();
    });
  }
}

function hideJobStatus() {
  const box = document.getElementById("job-status");
  if (!box) return;
  box.hidden = true;
  box.className = "job-status";
}

function setJobButtonsDisabled(disabled) {
  document.querySelectorAll("[data-job-command]").forEach((btn) => {
    btn.disabled = disabled;
  });
}

function setButtonLoading(btn, loading) {
  if (loading) {
    btn.classList.add("is-loading");
    btn.dataset.originalHtml = btn.innerHTML;
    const text = btn.textContent.trim();
    btn.innerHTML = `${icon("loader-2", 16, "spinner")} ${text}`;
    refreshIcons();
  } else {
    btn.classList.remove("is-loading");
    if (btn.dataset.originalHtml) btn.innerHTML = btn.dataset.originalHtml;
  }
}

// ---- Add HEI form ---------------------------------------------------------

async function handleHeiSubmit(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const message = document.getElementById("form-message");
  const submit = form.querySelector('button[type="submit"]');
  if (submit) setButtonLoading(submit, true);
  try {
    const res = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    message.innerHTML = `${icon("check", 18)} HEI added. Redirecting…`;
    message.className = "form-message success";
    refreshIcons();
    setTimeout(() => (window.location.href = "/heis"), 1000);
  } catch (err) {
    message.textContent = err.message;
    message.className = "form-message error";
  } finally {
    if (submit) setButtonLoading(submit, false);
  }
}

async function handleHeiDeleteClick(btn) {
  const name = btn.dataset.heiName;
  if (!name) return;
  if (!window.confirm(`Remove "${name}" from the scraper targets? This cannot be undone.`)) return;
  const row = btn.closest("tr");
  try {
    btn.disabled = true;
    const res = await fetch(`/api/heis/${encodeURIComponent(name)}`, { method: "DELETE" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (row) {
      row.style.transition = "opacity 200ms ease";
      row.style.opacity = "0";
      setTimeout(() => row.remove(), 200);
    }
  } catch (err) {
    window.alert(`Could not remove HEI: ${err.message}`);
    btn.disabled = false;
  }
}

document.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-hei-delete]");
  if (btn) handleHeiDeleteClick(btn);
});

// ---- Inline spinner animation --------------------------------------------

function addSpinnerStyles() {
  if (document.getElementById("app-spinner-styles")) return;
  const style = document.createElement("style");
  style.id = "app-spinner-styles";
  style.textContent = `
    .spinner { animation: spin 1s linear infinite; }
    @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
    .is-loading { position: relative; }
    .is-loading i[data-lucide] { vertical-align: text-bottom; }
  `;
  document.head.appendChild(style);
}
