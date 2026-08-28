// Status dot — quick reachability check against our own API on load.
(async function checkStatus() {
  const dot = document.getElementById("status-dot");
  try {
    const res = await fetch("/api/downloaded");
    if (res.ok) {
      dot.classList.add("ok");
      dot.title = "Connected";
    } else {
      throw new Error("bad response");
    }
  } catch {
    dot.classList.add("down");
    dot.title = "Unreachable";
  }
})();

// Tabs
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "downloaded") loadDownloaded();
    if (btn.dataset.tab === "settings") loadSettings();
  });
});

// Discover
const form = document.getElementById("discover-form");
const errorEl = document.getElementById("discover-error");
const resultsWrap = document.getElementById("results-wrap");
const resultsList = document.getElementById("results-list");
const resultsCount = document.getElementById("results-count");
const selectAll = document.getElementById("select-all");

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  errorEl.textContent = "";
  const fd = new FormData(form);
  const payload = {
    task: fd.get("task"),
    sort: fd.get("sort"),
    limit: fd.get("limit"),
    search: fd.get("search"),
    min_downloads: fd.get("min_downloads"),
    exclude_gated: fd.get("exclude_gated") === "on",
  };

  const submitBtn = form.querySelector("button[type=submit]");
  submitBtn.disabled = true;
  const originalLabel = submitBtn.innerHTML;
  submitBtn.textContent = "Searching…";

  try {
    const res = await fetch("/api/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Discover failed");
    renderResults(data.models);
  } catch (err) {
    errorEl.textContent = err.message;
    resultsWrap.hidden = true;
  } finally {
    submitBtn.disabled = false;
    submitBtn.innerHTML = originalLabel;
  }
});

function timeAgo(isoString) {
  if (!isoString) return null;
  const then = new Date(isoString);
  if (isNaN(then)) return null;
  const days = Math.floor((Date.now() - then.getTime()) / (1000 * 60 * 60 * 24));
  if (days < 1) return "today";
  if (days < 30) return `${days}d ago`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months}mo ago`;
  return `${Math.floor(months / 12)}y ago`;
}

function formatContext(n) {
  if (!n) return null;
  if (n >= 1000) return `${Math.round(n / 1000)}K context`;
  return `${n} context`;
}

function renderResults(models) {
  resultsList.innerHTML = "";
  if (!models.length) {
    errorEl.textContent = "No models matched. Try loosening filters.";
    resultsWrap.hidden = true;
    return;
  }
  resultsCount.textContent = `${models.length} model${models.length === 1 ? "" : "s"}`;

  models.forEach((m) => {
    const card = document.createElement("div");
    card.className = "model-card";

    const badges = [];
    if (m.pipeline_tag) badges.push(`<span class="chip chip-tag">${m.pipeline_tag}</span>`);
    if (m.library_name) badges.push(`<span class="chip chip-lib">${m.library_name}</span>`);
    if (m.license) badges.push(`<span class="chip chip-license">${m.license}</span>`);
    if (m.gated) badges.push('<span class="badge badge-gated">gated</span>');

    const extraTags = (m.tags || [])
      .filter((t) => t !== m.pipeline_tag && t !== m.library_name)
      .slice(0, 4)
      .map((t) => `<span class="chip chip-plain">${t}</span>`)
      .join("");

    const updated = timeAgo(m.last_modified);
    const sizeChip = m.size_human
      ? `<span class="stat-inline stat-size"><svg class="icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 8h10M7 12h10M7 16h6"/></svg>${m.size_human}</span>`
      : '<span class="stat-inline stat-size stat-unknown">size unknown</span>';

    const paramChip = m.param_count ? `<span class="chip chip-param">${m.param_count}</span>` : "";
    const contextStr = formatContext(m.context_length);
    const contextChip = contextStr ? `<span class="chip chip-context">${contextStr}</span>` : "";

    const description = m.description
      ? `<p class="model-description">${m.description}</p>`
      : "";

    card.innerHTML = `
      <label class="model-card-select">
        <input type="checkbox" class="row-select" value="${m.id}">
      </label>
      <div class="model-card-body">
        <div class="model-card-top">
          <span class="repo-cell model-name">${m.id}</span>
          ${updated ? `<span class="model-updated">updated ${updated}</span>` : ""}
        </div>
        <div class="model-card-badges">${badges.join("")}${paramChip}${contextChip}${extraTags}</div>
        ${description}
        <div class="model-card-stats">
          ${sizeChip}
          <span class="stat-inline"><svg class="icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>${m.downloads.toLocaleString()}</span>
          <span class="stat-inline"><svg class="icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.6l-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 21l7.8-7.8 1-1a5.5 5.5 0 0 0 0-7.8z"/></svg>${m.likes.toLocaleString()}</span>
        </div>
      </div>
    `;
    resultsList.appendChild(card);
  });
  resultsWrap.hidden = false;
  selectAll.checked = false;
}

selectAll.addEventListener("change", () => {
  document.querySelectorAll(".row-select").forEach((cb) => (cb.checked = selectAll.checked));
});

function selectedRepoIds() {
  return Array.from(document.querySelectorAll(".row-select:checked")).map((cb) => cb.value);
}

function humanSize(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = bytes, i = 0;
  while (size >= 1024 && i < units.length - 1) { size /= 1024; i++; }
  return `${size.toFixed(1)} ${units[i]}`;
}

// Download to Server
const pullServerBtn = document.getElementById("pull-server-btn");
const stopJobBtn = document.getElementById("stop-job-btn");
const jobLogWrap = document.getElementById("job-log-wrap");
const jobLog = document.getElementById("job-log");
const jobProgress = document.getElementById("job-progress");
const jobProgressLabel = document.getElementById("job-progress-label");
const jobProgressPct = document.getElementById("job-progress-pct");
const jobProgressFill = document.getElementById("job-progress-fill");
const browserFilesPanel = document.getElementById("browser-files");

let currentJobId = null;
const stopJobBtnDefaultHTML = stopJobBtn.innerHTML;

function colorizeLog(lines) {
  return lines
    .map((line) => {
      let cls = "";
      if (/\bdone:/.test(line) || line === "job complete") cls = "log-line-done";
      else if (/\bERROR\b/.test(line)) cls = "log-line-error";
      else if (/\bstopped\b/.test(line)) cls = "log-line-stopped";
      else if (/\bSKIP\b|up to date/.test(line)) cls = "log-line-skip";
      const escaped = line.replace(/&/g, "&amp;").replace(/</g, "&lt;");
      return cls ? `<span class="${cls}">${escaped}</span>` : escaped;
    })
    .join("\n");
}

function resetProgressBar() {
  jobProgressLabel.textContent = "Preparing…";
  jobProgressPct.textContent = "0%";
  jobProgressFill.style.width = "0%";
}

function updateProgressBar(p) {
  if (!p) return;
  const label = p.file_name ? `${p.file_name} (${p.file_index}/${p.file_count})` : "Preparing…";
  let pct = 0;
  if (p.job_bytes_total) {
    pct = Math.min(100, Math.round((p.job_bytes_done / p.job_bytes_total) * 100));
  } else if (p.file_bytes_total) {
    pct = Math.min(100, Math.round((p.file_bytes_done / p.file_bytes_total) * 100));
  }
  jobProgressLabel.textContent = label;
  jobProgressPct.textContent = `${pct}%`;
  jobProgressFill.style.width = `${pct}%`;
}

pullServerBtn.addEventListener("click", async () => {
  const repoIds = selectedRepoIds();
  if (!repoIds.length) {
    errorEl.textContent = "Select at least one model first.";
    return;
  }
  errorEl.textContent = "";
  pullServerBtn.disabled = true;
  jobLogWrap.hidden = false;
  jobProgress.hidden = false;
  resetProgressBar();
  browserFilesPanel.hidden = true;
  jobLog.innerHTML = "starting…";
  stopJobBtn.hidden = false;
  stopJobBtn.disabled = false;
  stopJobBtn.innerHTML = stopJobBtnDefaultHTML;

  const maxMbpsRaw = document.getElementById("max-mbps").value;
  const payload = {
    repo_ids: repoIds,
    gguf_only: document.getElementById("gguf-only").checked,
    force: document.getElementById("force-pull").checked,
    max_mbps: maxMbpsRaw ? Number(maxMbpsRaw) : null,
  };

  const res = await fetch("/api/pull", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    jobLog.innerHTML += `\n<span class="log-line-error">error: ${data.error}</span>`;
    pullServerBtn.disabled = false;
    stopJobBtn.hidden = true;
    jobProgress.hidden = true;
    return;
  }
  currentJobId = data.job_id;
  pollJob(data.job_id);
});

stopJobBtn.addEventListener("click", async () => {
  if (!currentJobId) return;
  stopJobBtn.disabled = true;
  stopJobBtn.textContent = "Stopping…";
  try {
    await fetch(`/api/jobs/${currentJobId}/cancel`, { method: "POST" });
  } catch {
    // the next poll tick will just keep showing the current state
  }
});

function pollJob(jobId) {
  const interval = setInterval(async () => {
    const res = await fetch(`/api/jobs/${jobId}`);
    const job = await res.json();
    jobLog.innerHTML = colorizeLog(job.logs);
    jobLog.scrollTop = jobLog.scrollHeight;
    updateProgressBar(job.progress);
    if (job.status === "done" || job.status === "error" || job.status === "cancelled") {
      clearInterval(interval);
      pullServerBtn.disabled = false;
      stopJobBtn.hidden = true;
      jobProgress.hidden = true;
      currentJobId = null;
      if (job.status === "done") loadDownloaded();
    }
  }, 1500);
}

// Download to Browser
const pullBrowserBtn = document.getElementById("pull-browser-btn");
const browserFilesList = document.getElementById("browser-files-list");

pullBrowserBtn.addEventListener("click", async () => {
  const repoIds = selectedRepoIds();
  if (!repoIds.length) {
    errorEl.textContent = "Select at least one model first.";
    return;
  }
  errorEl.textContent = "";
  pullBrowserBtn.disabled = true;
  jobLogWrap.hidden = true;
  jobProgress.hidden = true;
  browserFilesPanel.hidden = false;
  browserFilesList.innerHTML = "Loading file list…";

  try {
    const res = await fetch("/api/files", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo_ids: repoIds }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to list files");
    renderBrowserFiles(data.repos);
  } catch (err) {
    browserFilesList.innerHTML = "";
    errorEl.textContent = err.message;
  } finally {
    pullBrowserBtn.disabled = false;
  }
});

function renderBrowserFiles(repos) {
  browserFilesList.innerHTML = "";
  repos.forEach((repo) => {
    const box = document.createElement("div");
    box.className = "repo-files";
    if (repo.error) {
      box.innerHTML = `<h4>${repo.repo_id}</h4><p class="error">${repo.error}</p>`;
      browserFilesList.appendChild(box);
      return;
    }
    const gatedNote = repo.gated ? ' <span class="gated-note">gated — accept license on huggingface.co first</span>' : "";
    let html = `<h4>${repo.repo_id}${gatedNote}</h4><ul class="file-links">`;
    repo.files.forEach((f) => {
      html += `<li><a href="${f.url}" download target="_blank" rel="noopener">${f.name}</a> <span class="file-size">${humanSize(f.size)}</span></li>`;
    });
    html += "</ul>";
    box.innerHTML = html;
    browserFilesList.appendChild(box);
  });
}

// Downloaded tab
let downloadedCache = [];
let sortState = { field: "pulled_at", dir: -1 };

async function loadDownloaded() {
  const res = await fetch("/api/downloaded");
  const data = await res.json();
  downloadedCache = data.models || [];

  const statsRow = document.getElementById("downloaded-stats");
  if (!downloadedCache.length) {
    statsRow.innerHTML = "";
  } else {
    statsRow.innerHTML = `
      <div class="stat-card"><div class="stat-value">${downloadedCache.length}</div><div class="stat-label">Models</div></div>
      <div class="stat-card"><div class="stat-value">${data.total_size_human}</div><div class="stat-label">On disk</div></div>
    `;
  }
  renderDownloaded();
}

function renderDownloaded() {
  const body = document.getElementById("downloaded-body");
  const empty = document.getElementById("downloaded-empty");
  body.innerHTML = "";

  if (!downloadedCache.length) {
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  const sorted = [...downloadedCache].sort((a, b) => {
    const av = a[sortState.field], bv = b[sortState.field];
    if (av < bv) return -1 * sortState.dir;
    if (av > bv) return 1 * sortState.dir;
    return 0;
  });

  sorted.forEach((m) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="repo-cell">${m.repo_id}</td>
      <td>${m.size_human}</td>
      <td>${m.file_count}</td>
      <td>${m.pulled_by || ""}</td>
      <td>${m.pulled_at || ""}</td>
      <td class="repo-cell">${m.path || ""}</td>
      <td><button class="btn btn-outline btn-delete-row" data-repo="${m.repo_id}">Delete</button></td>
    `;
    body.appendChild(tr);
  });
}

document.getElementById("downloaded-body").addEventListener("click", async (e) => {
  const btn = e.target.closest(".btn-delete-row");
  if (!btn) return;
  const repoId = btn.dataset.repo;
  if (!confirm(`Delete ${repoId} from the NAS? This removes the files and can't be undone.`)) return;

  btn.disabled = true;
  btn.textContent = "Deleting…";
  try {
    const res = await fetch(`/api/downloaded/${repoId}`, { method: "DELETE" });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || "Delete failed");
    }
    loadDownloaded();
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "Delete";
    alert(err.message);
  }
});

document.querySelectorAll("#downloaded-table th.sortable").forEach((th) => {
  th.addEventListener("click", () => {
    const field = th.dataset.sort;
    if (sortState.field === field) {
      sortState.dir *= -1;
    } else {
      sortState = { field, dir: 1 };
    }
    document.querySelectorAll("#downloaded-table th.sortable").forEach((h) => h.classList.remove("sorted"));
    th.classList.add("sorted");
    renderDownloaded();
  });
});

// Settings (admin only — the tab/form only exist in the DOM if the user is admin)
const settingsForm = document.getElementById("settings-form");

async function loadSettings() {
  if (!settingsForm) return;
  const res = await fetch("/api/settings");
  if (!res.ok) return;
  const data = await res.json();
  document.getElementById("webhook-url").value = data.webhook_url || "";
  document.getElementById("webhook-format").value = data.webhook_format || "generic";
}

if (settingsForm) {
  const feedback = document.getElementById("settings-feedback");

  settingsForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    feedback.textContent = "";
    feedback.className = "settings-feedback";

    const payload = {
      webhook_url: document.getElementById("webhook-url").value.trim(),
      webhook_format: document.getElementById("webhook-format").value,
    };

    const submitBtn = settingsForm.querySelector("button[type=submit]");
    submitBtn.disabled = true;
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Save failed");
      feedback.textContent = "Saved.";
      feedback.classList.add("settings-feedback-ok");
    } catch (err) {
      feedback.textContent = err.message;
      feedback.classList.add("settings-feedback-error");
    } finally {
      submitBtn.disabled = false;
    }
  });

  document.getElementById("test-webhook-btn").addEventListener("click", async () => {
    feedback.textContent = "";
    feedback.className = "settings-feedback";
    const btn = document.getElementById("test-webhook-btn");
    btn.disabled = true;
    btn.textContent = "Sending…";
    try {
      const res = await fetch("/api/settings/test-webhook", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Test failed");
      feedback.textContent = "Test notification sent.";
      feedback.classList.add("settings-feedback-ok");
    } catch (err) {
      feedback.textContent = err.message;
      feedback.classList.add("settings-feedback-error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Send test notification";
    }
  });
}
