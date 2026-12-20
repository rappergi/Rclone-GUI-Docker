let state = {
  currentTab: "dashboard",
  jobs: [],
  serviceAccounts: [],
  sharedDrives: [],
  activeJobs: [],
  folderMode: "local",
  folderCurrentPath: "",
  folderSelectedFile: null,
  folderLastData: null,
  hostSaInfo: null,
  pollTimer: null,
  sessionTimer: null,
  sessionExpiresAt: null,
  clearTgTokenPending: false,
  tmpConfInRam: false,
};

// -------------------- Utilities --------------------

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function escapeJsArg(str) {
  return String(str ?? "")
    .replace(/\\/g, "\\\\")
    .replace(/'/g, "\\'")
    .replace(/\r?\n/g, " ")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatBytes(bytes) {
  const val = Math.max(0, Number(bytes || 0));
  if (val === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let idx = 0;
  let num = val;
  while (num >= 1024 && idx < units.length - 1) {
    num /= 1024;
    idx++;
  }
  return `${idx === 0 ? Math.round(num) : num.toFixed(2)} ${units[idx]}`;
}

function formatEta(sec) {
  if (sec === null || sec === undefined || sec < 0) return "--";
  const s = Math.round(sec);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}p ${s % 60}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}p`;
}

function formatDateTime(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("vi-VN", { hour12: false });
  } catch {
    return iso;
  }
}

function showToast(msg, type = "info") {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function stopBackgroundTimers() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  if (state.sessionTimer) {
    clearInterval(state.sessionTimer);
    state.sessionTimer = null;
  }
}

async function forceAutoLogout(reasonMsg) {
  stopBackgroundTimers();
  state.sessionExpiresAt = null;
  document.querySelectorAll(".modal-backdrop.open").forEach((m) => m.classList.remove("open"));
  try {
    await fetch("/api/auth/logout", { method: "POST" });
  } catch {
    // ignore
  }
  const overlay = document.getElementById("loginOverlay");
  if (!overlay.classList.contains("open")) {
    overlay.classList.add("open");
    if (reasonMsg) showToast(reasonMsg, "error");
  }
}

async function api(url, options = {}) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (opts.body && !(opts.body instanceof FormData) && typeof opts.body === "object") {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(url, opts);
  const data = await resp.json().catch(() => ({}));
  if (resp.status === 401 && !url.includes("/api/auth/login")) {
    await forceAutoLogout(data.detail || "Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.");
    throw new Error(data.detail || "Phiên đăng nhập đã hết hạn.");
  }
  if (!resp.ok) {
    throw new Error(data.detail || `Lỗi HTTP ${resp.status}`);
  }
  return data;
}

// -------------------- Auth & Navigation --------------------

function startSessionCountdown(expiresAtEpochSec) {
  if (state.sessionTimer) clearInterval(state.sessionTimer);
  state.sessionExpiresAt = expiresAtEpochSec;
  const logoutBtn = document.getElementById("logoutBtn");
  if (!expiresAtEpochSec) {
    logoutBtn.textContent = "Đăng xuất";
    return;
  }

  const tick = () => {
    const rem = Math.floor(state.sessionExpiresAt - Date.now() / 1000);
    if (rem <= 0) {
      forceAutoLogout("Đã hết thời gian phiên đăng nhập, vui lòng đăng nhập lại.");
      return;
    }
    const mins = Math.floor(rem / 60);
    const secs = rem % 60;
    logoutBtn.textContent = mins >= 60
      ? `Đăng xuất (${Math.floor(mins / 60)}h ${mins % 60}p)`
      : `Đăng xuất (${mins}p ${String(secs).padStart(2, "0")}s)`;
  };
  tick();
  state.sessionTimer = setInterval(tick, 1000);
}

async function syncSessionStatus() {
  const auth = await fetch("/api/auth/status").then((r) => r.json());
  const logoutBtn = document.getElementById("logoutBtn");
  logoutBtn.style.display = auth.auth_enabled ? "inline-flex" : "none";
  if (auth.auth_enabled && auth.authenticated && auth.expires_at) {
    startSessionCountdown(auth.expires_at);
  } else if (auth.auth_enabled && !auth.authenticated) {
    await forceAutoLogout("Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.");
  }
  return auth;
}

async function checkAuthAndBoot() {
  const auth = await fetch("/api/auth/status").then((r) => r.json());
  const logoutBtn = document.getElementById("logoutBtn");
  logoutBtn.style.display = auth.auth_enabled ? "inline-flex" : "none";

  if (auth.auth_enabled && !auth.authenticated) {
    document.getElementById("loginOverlay").classList.add("open");
    return;
  }
  document.getElementById("loginOverlay").classList.remove("open");
  if (auth.auth_enabled && auth.expires_at) {
    startSessionCountdown(auth.expires_at);
  }
  await refreshAll();
  startLivePolling();
}

document.getElementById("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const password = document.getElementById("loginPassword").value;
  try {
    await api("/api/auth/login", { method: "POST", body: { password } });
    document.getElementById("loginPassword").value = "";
    document.getElementById("loginOverlay").classList.remove("open");
    showToast("Đăng nhập thành công!", "success");
    await checkAuthAndBoot();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("logoutBtn").addEventListener("click", async () => {
  await api("/api/auth/logout", { method: "POST" });
  location.reload();
});

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.tab;
    state.currentTab = tab;
    document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b === btn));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    if (tab === "logs") {
      loadRuns();
      loadSettings();
    } else if (tab === "sa") {
      loadServiceAccounts();
    } else if (tab === "drives") {
      loadSharedDrives();
    } else if (tab === "jobs") {
      loadJobs();
    } else if (tab === "dashboard") {
      loadDashboard();
    }
  });
});

async function refreshAll() {
  await Promise.all([loadDashboard(), loadJobs(), loadServiceAccounts(), loadSharedDrives()]);
}

function startLivePolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    try {
      const res = await api("/api/jobs/active");
      const prevCount = state.activeJobs.length;
      state.activeJobs = res.items || [];
      if (res.system_health) {
        renderSystemHealth(res.system_health, state.tmpConfInRam);
      }
      updateActiveBadge();
      if (state.currentTab === "dashboard") {
        renderLiveJobs();
      }
      if (prevCount > 0 && state.activeJobs.length === 0) {
        await refreshAll();
        if (state.currentTab === "logs") await loadRuns();
      }
    } catch {
      // Bỏ qua lỗi mạng tạm thời khi polling
    }
  }, 1600);
}

function updateActiveBadge() {
  const badge = document.getElementById("activeJobsBadge");
  const count = state.activeJobs.length;
  badge.style.display = count > 0 ? "inline-block" : "none";
  badge.textContent = String(count);
  document.getElementById("kpiActiveCount").textContent = String(count);
}

// -------------------- Dashboard --------------------

function renderSystemHealth(h, tmpInRam = false) {
  if (!h) return;
  const chips = [];
  if (h.cpu_temp_c !== null && h.cpu_temp_c !== undefined) {
    const t = Number(h.cpu_temp_c);
    const color = t >= 78 ? "#f87171" : t >= 66 ? "#fbbf24" : "#34d399";
    chips.push(`<div class="health-chip">🌡️ CPU Pi: <strong style="color:${color};">${t.toFixed(1)}°C</strong>${h.load_1m !== null && h.load_1m !== undefined ? ` <span class="hint">(Load ${h.load_1m})</span>` : ""}</div>`);
  }
  if (h.memory) {
    chips.push(
      `<div class="health-chip">🧠 RAM: <strong>${formatBytes(h.memory.used_bytes)}</strong> / ${formatBytes(h.memory.total_bytes)} (${h.memory.percent}%)</div>`
    );
  }
  if (h.data_disk) {
    chips.push(
      `<div class="health-chip">💾 Ổ /data trống: <strong>${formatBytes(h.data_disk.free_bytes)}</strong> / ${formatBytes(h.data_disk.total_bytes)}</div>`
    );
  }
  if (tmpInRam) {
    chips.push(`<div class="health-chip">🛡️ Bảo vệ thẻ nhớ SD: <strong style="color:#34d399;">RAM Disk (/dev/shm)</strong></div>`);
  }

  const bar = document.getElementById("piHealthBar");
  if (bar) bar.innerHTML = chips.join("");

  const sideEl = document.getElementById("sidebarPiHealthText");
  if (sideEl) {
    const parts = [];
    if (h.cpu_temp_c !== null && h.cpu_temp_c !== undefined) parts.push(`${h.cpu_temp_c}°C`);
    if (h.memory) parts.push(`RAM ${h.memory.percent}%`);
    sideEl.textContent = parts.join(" • ");
  }
}

async function loadDashboard() {
  const d = await api("/api/dashboard");
  document.getElementById("rcloneVersionText").textContent = d.rclone.available
    ? `${d.rclone.version} (${d.rclone.arch || "linux"})`
    : d.rclone.version;
  document.getElementById("sysTimezoneText").textContent = `TZ: ${d.timezone}`;

  state.tmpConfInRam = Boolean(d.tmp_conf_in_ram);
  renderSystemHealth(d.system_health, state.tmpConfInRam);

  document.getElementById("kpiSaReady").textContent = `${d.sa_summary.ready} / ${d.sa_summary.total}`;
  document.getElementById("kpiSaCapacity").textContent = `Khả dụng hôm nay: ~${d.sa_summary.daily_capacity_gb} GB`;
  document.getElementById("kpiBytes24h").textContent = formatBytes(d.sa_summary.bytes_24h_total);
  document.getElementById("kpiSaCooldown").textContent = `${d.sa_summary.cooldown} SA đang nghỉ cooldown`;
  document.getElementById("kpiDrivesCount").textContent = String(d.shared_drives_total);
  document.getElementById("kpiTotalJobs").textContent = `Trên tổng số ${d.jobs_total} tác vụ`;

  state.activeJobs = d.active_jobs || [];
  updateActiveBadge();
  renderLiveJobs();
}

function renderLiveJobs() {
  const box = document.getElementById("liveJobsContainer");
  if (!state.activeJobs.length) {
    box.innerHTML = `<div class="empty-state">Hiện không có tác vụ nào đang truyền tải.</div>`;
    return;
  }

  box.innerHTML = state.activeJobs
    .map((aj) => {
      const filesHtml = (aj.transferring || [])
        .map(
          (f) => `
          <div class="file-transfer-item">
            <span class="mono" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(f.name)}</span>
            <span style="white-space:nowrap; color:#93c5fd;">${f.percentage}% (${formatBytes(f.speed)}/s)</span>
          </div>`
        )
        .join("");

      return `
        <div class="live-job-box">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
            <div>
              <strong style="font-size:15px;">${escapeHtml(aj.job_name)}</strong>
              ${aj.phase === "queued" ? '<span class="badge badge-warning" style="margin-left:8px;">⏳ ĐANG XẾP HÀNG CHỜ</span>' : ""}
              <span class="badge badge-running" style="margin-left:8px;">${aj.job_type === "drive_to_drive" ? "☁️⇄☁️ SERVER-SIDE CLONE • " : ""}${escapeHtml(aj.sync_mode.toUpperCase())}${aj.trigger_type === "dry_run" ? " • DRY-RUN" : ""}</span>
            </div>
            <button class="btn btn-sm btn-danger" onclick="stopJob(${aj.job_id})">⏹ Dừng ngay</button>
          </div>

          <div style="margin-top:12px;">
            <div style="display:flex; justify-content:space-between; font-size:12.5px; margin-bottom:5px;">
              <span>Đã tải: <strong>${formatBytes(aj.bytes_transferred)}</strong> / ${formatBytes(aj.total_bytes)} (${aj.files_transferred}/${aj.total_files} file)</span>
              <strong>${aj.percentage}%</strong>
            </div>
            <div class="progress-track">
              <div class="progress-fill" style="width:${Math.min(100, aj.percentage)}%"></div>
            </div>
          </div>

          <div class="live-meta-grid">
            <div class="live-stat">
              <span>Tốc độ hiện tại</span>
              <strong>${formatBytes(aj.speed_bps)}/s</strong>
            </div>
            <div class="live-stat">
              <span>Thời gian còn lại (ETA)</span>
              <strong>${formatEta(aj.eta_seconds)}</strong>
            </div>
            <div class="live-stat">
              <span>Service Account đang dùng</span>
              <strong class="mono">${escapeHtml(aj.current_sa_email || "Đang khởi tạo...")}</strong>
            </div>
            <div class="live-stat">
              <span>Số lần xoay vòng SA</span>
              <strong>${aj.sa_rotations} lần</strong>
            </div>
          </div>

          ${filesHtml ? `<div class="file-transfer-list">${filesHtml}</div>` : ""}
          <div class="console-box">${escapeHtml((aj.logs || []).join("\n"))}</div>
        </div>
      `;
    })
    .join("");
}

// -------------------- Jobs & Cron --------------------

async function loadJobs() {
  const res = await api("/api/jobs");
  state.jobs = res.items || [];
  renderJobsTables();
}

function statusBadgeHtml(st, isRunning) {
  if (st === "queued") return `<span class="badge badge-warning">⏳ Chờ hàng đợi</span>`;
  if (isRunning || st === "running") return `<span class="badge badge-running">⚡ Đang chạy</span>`;
  if (st === "success") return `<span class="badge badge-success">✓ Thành công</span>`;
  if (st === "quota_exhausted") return `<span class="badge badge-warning">⚠ Hết sạch SA</span>`;
  if (st === "failed") return `<span class="badge badge-failed">✕ Gặp lỗi</span>`;
  if (st === "cancelled") return `<span class="badge badge-muted">⏹ Đã dừng</span>`;
  return `<span class="badge badge-muted">Chưa chạy</span>`;
}

function formatJobSourceHtml(j, compact = false) {
  const isClone = j.job_type === "drive_to_drive";
  const icon = j.source_is_file ? "📄" : "📁";
  if (isClone) {
    const srcName = escapeHtml(j.src_shared_drive_name || j.src_shared_drive_id);
    const dstName = escapeHtml(j.shared_drive_name || j.shared_drive_id);
    const srcSub = j.source_path ? `/${escapeHtml(j.source_path)}` : "";
    const dstSub = j.dest_path ? `/${escapeHtml(j.dest_path)}` : "";
    if (compact) {
      return `☁️ ${srcName}${srcSub} → ☁️ ${dstName}${dstSub}`;
    }
    return `
      <div style="color:#34d399;">☁️ Nguồn (${j.source_is_file ? "File" : "Thư mục"}): ${srcName}${srcSub}</div>
      <div style="color:#60a5fa;">☁️ Đích: ${dstName}${dstSub}</div>
    `;
  }
  if (compact) {
    return `${icon} /data/${escapeHtml(j.source_path)} → ${escapeHtml(j.shared_drive_name || j.shared_drive_id)}/${escapeHtml(j.dest_path)}`;
  }
  return `
    <div>${icon} ${j.source_is_file ? "File Pi" : "Thư mục Pi"}: /data/${escapeHtml(j.source_path)}</div>
    <div style="color:#60a5fa;">☁️ Đích: ${escapeHtml(j.shared_drive_name || j.shared_drive_id)}/${escapeHtml(j.dest_path)}</div>
  `;
}

function renderJobsTables() {
  const quickBox = document.getElementById("quickJobsContainer");
  const fullBox = document.getElementById("jobsTableContainer");

  if (!state.jobs.length) {
    const empty = `<div class="empty-state">Chưa có tác vụ nào. Hãy bấm <strong>+ Đồng bộ Pi → Drive</strong> hoặc <strong>☁️⇄☁️ Clone Shared Drive</strong> để bắt đầu.</div>`;
    quickBox.innerHTML = empty;
    fullBox.innerHTML = empty;
    return;
  }

  quickBox.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Tác vụ</th>
          <th>Nguồn → Đích</th>
          <th>Lịch kế tiếp</th>
          <th>Trạng thái</th>
          <th>Thao tác nhanh</th>
        </tr>
      </thead>
      <tbody>
        ${state.jobs
          .map(
            (j) => `
          <tr>
            <td>
              <strong>${escapeHtml(j.name)}</strong>
              ${j.job_type === "drive_to_drive" ? '<span class="badge badge-ready">☁️⇄☁️ CLONE</span>' : ""}
              <span class="badge badge-muted">${escapeHtml(j.sync_mode.toUpperCase())}</span>
            </td>
            <td class="mono">${formatJobSourceHtml(j, true)}</td>
            <td>${j.cron_expr && j.enabled ? formatDateTime(j.next_run_at) : '<span class="hint">Thủ công</span>'}</td>
            <td>${statusBadgeHtml(j.last_status, j.is_running)}</td>
            <td>
              <div class="btn-row">
                ${
                  j.is_running
                    ? `<button class="btn btn-sm btn-danger" onclick="stopJob(${j.id})">⏹ Dừng</button>`
                    : `<button class="btn btn-sm btn-primary" onclick="runJob(${j.id}, false)">▶ Chạy ngay</button>
                       <button class="btn btn-sm" onclick="runJob(${j.id}, true)" title="Chạy thử không ghi file thật">🧪 Dry-run</button>`
                }
              </div>
            </td>
          </tr>`
          )
          .join("")}
      </tbody>
    </table>
  `;

  fullBox.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Tên tác vụ</th>
          <th>Đường dẫn đồng bộ / Clone</th>
          <th>Chế độ &amp; Luồng</th>
          <th>Lịch Cron</th>
          <th>Trạng thái</th>
          <th>Hành động</th>
        </tr>
      </thead>
      <tbody>
        ${state.jobs
          .map(
            (j) => `
          <tr>
            <td>
              <strong>${escapeHtml(j.name)}</strong>
              <div class="hint">Chạy gần nhất: ${formatDateTime(j.last_run_at)}</div>
            </td>
            <td class="mono">${formatJobSourceHtml(j, false)}</td>
            <td>
              ${j.job_type === "drive_to_drive" ? '<span class="badge badge-ready">SERVER-SIDE</span> ' : ""}
              <span class="badge badge-muted">${escapeHtml(j.sync_mode.toUpperCase())}</span>
              <div class="hint">${j.transfers} luồng${j.tpslimit ? ` • TPS ${j.tpslimit}` : ""}${j.fast_list ? " • fast-list" : ""}${j.job_type !== "drive_to_drive" ? ` • ${escapeHtml(j.chunk_size)}${j.bwlimit ? ` • ${escapeHtml(j.bwlimit)}` : ""}` : ""}</div>
            </td>
            <td>
              ${
                j.cron_expr
                  ? `<span class="mono">${escapeHtml(j.cron_expr)}</span>
                     <div class="hint">${j.enabled ? "Kế tiếp: " + formatDateTime(j.next_run_at) : "Đã tạm tắt lịch"}</div>`
                  : `<span class="hint">Chỉ chạy thủ công</span>`
              }
            </td>
            <td>${statusBadgeHtml(j.last_status, j.is_running)}</td>
            <td>
              <div class="btn-row">
                <button class="btn btn-sm btn-primary" onclick="runJob(${j.id}, false)">▶ Chạy</button>
                <button class="btn btn-sm" onclick="openJobModal(${j.id})">Sửa</button>
                <button class="btn btn-sm btn-danger" onclick="deleteJob(${j.id})">Xóa</button>
              </div>
            </td>
          </tr>`
          )
          .join("")}
      </tbody>
    </table>
  `;
}

async function runJob(jobId, dryRun = false) {
  try {
    await api(`/api/jobs/${jobId}/run`, { method: "POST", body: { dry_run: dryRun } });
    showToast(dryRun ? "Đã bắt đầu chạy thử (Dry-run)!" : "Đã khởi chạy tác vụ đồng bộ!", "success");
    document.querySelector('[data-tab="dashboard"]').click();
    await loadDashboard();
    await loadJobs();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function stopJob(jobId) {
  try {
    await api(`/api/jobs/${jobId}/stop`, { method: "POST" });
    showToast("Đã gửi lệnh dừng tiến trình.", "info");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function deleteJob(jobId) {
  if (!confirm("Bạn có chắc muốn xóa tác vụ đồng bộ này?")) return;
  try {
    await api(`/api/jobs/${jobId}`, { method: "DELETE" });
    showToast("Đã xóa tác vụ.", "success");
    await refreshAll();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function populateDriveSelect(selectedDestId = "", selectedSrcId = "") {
  const destSel = document.getElementById("jobSharedDrive");
  const srcSel = document.getElementById("jobSrcSharedDrive");
  if (!state.sharedDrives.length) {
    const emptyOpt = `<option value="">-- Bấm 🔍 bên cạnh để quét Bộ nhớ dùng chung --</option>`;
    destSel.innerHTML = emptyOpt;
    if (srcSel) srcSel.innerHTML = emptyOpt;
    return;
  }
  const buildOpts = (selId) =>
    state.sharedDrives
      .map(
        (d) =>
          `<option value="${escapeHtml(d.id)}" data-name="${escapeHtml(d.name)}" ${d.id === selId ? "selected" : ""}>
            ${escapeHtml(d.name)} (${escapeHtml(d.id.slice(0, 10))}...)
          </option>`
      )
      .join("");
  destSel.innerHTML = buildOpts(selectedDestId);
  if (srcSel) srcSel.innerHTML = buildOpts(selectedSrcId);
}

function toggleJobTypeFields() {
  const jobType = document.getElementById("jobType").value;
  const isClone = jobType === "drive_to_drive";
  document.getElementById("localSourceGroup").style.display = isClone ? "none" : "flex";
  document.getElementById("driveSourceGroup").style.display = isClone ? "grid" : "none";
  document.getElementById("bwlimitGroup").style.display = isClone ? "none" : "flex";
}

function applyCronPreset() {
  const preset = document.getElementById("jobCronPreset").value;
  const customGroup = document.getElementById("customCronGroup");
  const exprInput = document.getElementById("jobCronExpr");
  if (preset === "custom") {
    customGroup.style.display = "flex";
  } else {
    customGroup.style.display = "none";
    exprInput.value = preset;
  }
}

function openJobModal(editJobId = null, defaultType = "local_to_drive") {
  populateDriveSelect();
  const form = document.getElementById("jobForm");
  form.reset();
  document.getElementById("jobId").value = "";
  document.getElementById("jobSourceIsFile").value = "0";
  document.getElementById("jobType").value = defaultType;

  if (editJobId) {
    const j = state.jobs.find((x) => x.id === editJobId);
    if (j) {
      const jType = j.job_type || "local_to_drive";
      document.getElementById("jobId").value = j.id;
      document.getElementById("jobType").value = jType;
      document.getElementById("jobName").value = j.name;
      document.getElementById("jobSourceIsFile").value = j.source_is_file ? "1" : "0";
      if (jType === "drive_to_drive") {
        document.getElementById("jobRemoteSourcePath").value = j.source_path || "";
        populateDriveSelect(j.shared_drive_id, j.src_shared_drive_id || "");
      } else {
        document.getElementById("jobSourcePath").value = j.source_path || "";
        populateDriveSelect(j.shared_drive_id, "");
      }
      document.getElementById("jobDestPath").value = j.dest_path;
      document.getElementById("jobSyncMode").value = j.sync_mode;
      document.getElementById("jobBwlimit").value = j.bwlimit || "";
      document.getElementById("jobTransfers").value = j.transfers || 4;
      document.getElementById("jobChunkSize").value = j.chunk_size || "32M";
      document.getElementById("jobTpslimit").value = String(j.tpslimit || 0);
      document.getElementById("jobFastList").checked = Boolean(j.fast_list);
      document.getElementById("jobExcludes").value = j.exclude_patterns || "";
      document.getElementById("jobEnabled").checked = Boolean(j.enabled);

      const presets = ["", "*/30 * * * *", "0 * * * *", "0 */6 * * *", "0 2 * * *"];
      const cronVal = j.cron_expr || "";
      if (presets.includes(cronVal)) {
        document.getElementById("jobCronPreset").value = cronVal;
        document.getElementById("customCronGroup").style.display = "none";
      } else {
        document.getElementById("jobCronPreset").value = "custom";
        document.getElementById("customCronGroup").style.display = "flex";
      }
      document.getElementById("jobCronExpr").value = cronVal;
    }
  } else {
    if (defaultType === "drive_to_drive" && state.sharedDrives.length >= 2) {
      populateDriveSelect(state.sharedDrives[1].id, state.sharedDrives[0].id);
    }
    applyCronPreset();
  }

  toggleJobTypeFields();
  document.getElementById("jobModalTitle").textContent = editJobId
    ? "Chỉnh sửa tác vụ"
    : document.getElementById("jobType").value === "drive_to_drive"
      ? "Tạo tác vụ Clone Shared Drive (Server-Side)"
      : "Tạo tác vụ Đồng bộ Pi → Shared Drive";
  document.getElementById("jobModal").classList.add("open");
}

function closeJobModal() {
  document.getElementById("jobModal").classList.remove("open");
}

document.getElementById("jobForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const id = document.getElementById("jobId").value;
  const jobType = document.getElementById("jobType").value;
  const isClone = jobType === "drive_to_drive";

  const driveSel = document.getElementById("jobSharedDrive");
  const selectedDestOpt = driveSel.options[driveSel.selectedIndex];
  if (!driveSel.value) {
    showToast("Vui lòng chọn Bộ nhớ dùng chung đích.", "error");
    return;
  }

  const srcDriveSel = document.getElementById("jobSrcSharedDrive");
  const selectedSrcOpt = srcDriveSel.options[srcDriveSel.selectedIndex];
  if (isClone && !srcDriveSel.value) {
    showToast("Vui lòng chọn Bộ nhớ dùng chung nguồn.", "error");
    return;
  }

  const preset = document.getElementById("jobCronPreset").value;
  const cronExpr = preset === "custom" ? document.getElementById("jobCronExpr").value.trim() : preset;

  const payload = {
    name: document.getElementById("jobName").value.trim(),
    job_type: jobType,
    src_shared_drive_id: isClone ? srcDriveSel.value : "",
    src_shared_drive_name: isClone && selectedSrcOpt ? selectedSrcOpt.getAttribute("data-name") || "" : "",
    source_path: isClone
      ? document.getElementById("jobRemoteSourcePath").value.trim()
      : document.getElementById("jobSourcePath").value.trim(),
    source_is_file: document.getElementById("jobSourceIsFile").value === "1",
    shared_drive_id: driveSel.value,
    shared_drive_name: selectedDestOpt ? selectedDestOpt.getAttribute("data-name") || "" : "",
    dest_path: document.getElementById("jobDestPath").value.trim(),
    sync_mode: document.getElementById("jobSyncMode").value,
    cron_expr: cronExpr,
    enabled: document.getElementById("jobEnabled").checked,
    bwlimit: isClone ? "" : document.getElementById("jobBwlimit").value.trim(),
    transfers: Number(document.getElementById("jobTransfers").value || 4),
    chunk_size: document.getElementById("jobChunkSize").value,
    tpslimit: Number(document.getElementById("jobTpslimit").value || 0),
    fast_list: document.getElementById("jobFastList").checked,
    exclude_patterns: document.getElementById("jobExcludes").value.trim(),
  };

  try {
    if (id) {
      await api(`/api/jobs/${id}`, { method: "PUT", body: payload });
      showToast("Đã cập nhật tác vụ!", "success");
    } else {
      await api("/api/jobs", { method: "POST", body: payload });
      showToast(isClone ? "Đã tạo tác vụ Clone Server-Side mới!" : "Đã tạo tác vụ đồng bộ mới!", "success");
    }
    closeJobModal();
    await refreshAll();
  } catch (err) {
    showToast(err.message, "error");
  }
});

// -------------------- Visual Folder & File Picker --------------------

function canPickSingleFileInCurrentMode() {
  return state.folderMode === "local" || state.folderMode === "remote_src";
}

async function openFolderPicker(mode) {
  state.folderMode = mode;
  state.folderSelectedFile = null;
  document.getElementById("folderSearchInput").value = "";

  if (mode === "remote_dst" || mode === "remote") {
    const driveId = document.getElementById("jobSharedDrive").value;
    if (!driveId) {
      showToast("Hãy chọn Bộ nhớ dùng chung đích trước khi duyệt.", "error");
      return;
    }
    state.folderCurrentPath = document.getElementById("jobDestPath").value.trim();
    document.getElementById("folderModalTitle").textContent = "Chọn thư mục ĐÍCH trên Shared Drive";
    document.getElementById("folderCurrentPathText").textContent = `DestDrive:/${state.folderCurrentPath}`;
    document.getElementById("mkdirRemoteBtn").style.display = "inline-flex";
  } else if (mode === "remote_src") {
    const srcDriveId = document.getElementById("jobSrcSharedDrive").value;
    if (!srcDriveId) {
      showToast("Hãy chọn Bộ nhớ dùng chung nguồn trước khi duyệt.", "error");
      return;
    }
    state.folderCurrentPath = document.getElementById("jobRemoteSourcePath").value.trim();
    document.getElementById("folderModalTitle").textContent = "Chọn Thư mục hoặc File NGUỒN trên Shared Drive";
    document.getElementById("folderCurrentPathText").textContent = `SourceDrive:/${state.folderCurrentPath}`;
    document.getElementById("mkdirRemoteBtn").style.display = "none";
  } else {
    state.folderCurrentPath = document.getElementById("jobSourcePath").value.trim();
    document.getElementById("folderModalTitle").textContent = "Chọn Thư mục hoặc File trên Raspberry Pi (/data)";
    document.getElementById("folderCurrentPathText").textContent = `/data/${state.folderCurrentPath}`;
    document.getElementById("mkdirRemoteBtn").style.display = "none";
  }
  updateFolderPickerFooterUI();
  document.getElementById("folderModal").classList.add("open");
  await loadFolderLevel(state.folderCurrentPath);
}

function closeFolderPicker() {
  document.getElementById("folderModal").classList.remove("open");
}

function updateFolderPickerFooterUI() {
  const banner = document.getElementById("selectedFileBanner");
  const bannerText = document.getElementById("selectedFileText");
  const confirmBtn = document.getElementById("confirmFolderBtn");

  if (canPickSingleFileInCurrentMode() && state.folderSelectedFile) {
    banner.style.display = "flex";
    const prefix = state.folderMode === "local" ? "/data/" : "SourceDrive:/";
    bannerText.textContent = `📄 Đang chọn file: ${prefix}${state.folderSelectedFile}`;
    confirmBtn.textContent = "Chọn file này";
  } else {
    banner.style.display = "none";
    confirmBtn.textContent = "Chọn cả thư mục hiện tại";
  }
}

function selectFileInPicker(filePath, confirmImmediately = false) {
  state.folderSelectedFile = filePath;
  updateFolderPickerFooterUI();
  renderFolderBrowserItems();
  if (confirmImmediately) {
    confirmFolderSelection();
  }
}

function clearSelectedFileInPicker() {
  state.folderSelectedFile = null;
  updateFolderPickerFooterUI();
  renderFolderBrowserItems();
}

async function loadFolderLevel(subpath = "") {
  const listEl = document.getElementById("folderBrowserList");
  listEl.innerHTML = `<div class="empty-state">Đang tải danh sách...</div>`;
  state.folderSelectedFile = null;
  document.getElementById("folderSearchInput").value = "";
  try {
    let data;
    if (state.folderMode === "local") {
      data = await api(`/api/fs/local?subpath=${encodeURIComponent(subpath)}`);
      state.folderCurrentPath = data.current_path;
      state.folderSelectedFile = data.selected_file || null;
      document.getElementById("folderCurrentPathText").textContent = `/data/${data.current_path}`;
    } else if (state.folderMode === "remote_src") {
      const srcDriveId = document.getElementById("jobSrcSharedDrive").value;
      data = await api(
        `/api/fs/remote?shared_drive_id=${encodeURIComponent(srcDriveId)}&subpath=${encodeURIComponent(subpath)}&include_files=true`
      );
      state.folderCurrentPath = data.current_path;
      state.folderSelectedFile = data.selected_file || null;
      document.getElementById("folderCurrentPathText").textContent = `SourceDrive:/${data.current_path}`;
    } else {
      const driveId = document.getElementById("jobSharedDrive").value;
      data = await api(`/api/fs/remote?shared_drive_id=${encodeURIComponent(driveId)}&subpath=${encodeURIComponent(subpath)}`);
      state.folderCurrentPath = data.current_path;
      document.getElementById("folderCurrentPathText").textContent = `DestDrive:/${data.current_path}`;
    }
    state.folderLastData = data;
    updateFolderPickerFooterUI();
    renderFolderBrowserItems();
  } catch (err) {
    if (subpath) {
      await loadFolderLevel("");
    } else {
      listEl.innerHTML = `<div class="empty-state" style="color:#f87171;">${escapeHtml(err.message)}</div>`;
    }
  }
}

function renderFolderBrowserItems() {
  const listEl = document.getElementById("folderBrowserList");
  const data = state.folderLastData;
  if (!data) return;

  const q = (document.getElementById("folderSearchInput").value || "").trim().toLowerCase();
  const folders = (data.folders || []).filter((f) => !q || f.name.toLowerCase().includes(q));
  const allowFiles = canPickSingleFileInCurrentMode();
  const files = allowFiles ? (data.files || []).filter((f) => !q || f.name.toLowerCase().includes(q)) : [];

  let html = "";
  if (data.parent_path !== null && data.parent_path !== undefined) {
    html += `<div class="folder-item" onclick="loadFolderLevel('${escapeJsArg(data.parent_path)}')">
      <span>⬅️ .. (Quay lên thư mục cha)</span>
    </div>`;
  }

  if (folders.length) {
    html += `<div class="folder-section-label">Thư mục (${folders.length})</div>`;
    html += folders
      .map(
        (f) => `
        <div class="folder-item" onclick="loadFolderLevel('${escapeJsArg(f.path)}')">
          <span>📁 ${escapeHtml(f.name)}</span>
          <span class="hint">Mở thư mục →</span>
        </div>`
      )
      .join("");
  }

  if (allowFiles && files.length) {
    html += `<div class="folder-section-label">Tệp tin đơn lẻ (${files.length})</div>`;
    html += files
      .map((f) => {
        const isSel = state.folderSelectedFile === f.path;
        return `
        <div class="folder-item ${isSel ? "selected" : ""}" onclick="selectFileInPicker('${escapeJsArg(f.path)}', false)" ondblclick="selectFileInPicker('${escapeJsArg(f.path)}', true)">
          <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; padding-right:8px;">📄 ${escapeHtml(f.name)}</span>
          <div style="display:flex; align-items:center; gap:8px; flex-shrink:0;">
            <span class="hint">${formatBytes(f.size)}</span>
            <button type="button" class="btn btn-sm btn-primary" onclick="event.stopPropagation(); selectFileInPicker('${escapeJsArg(f.path)}', true)">Chọn file</button>
          </div>
        </div>`;
      })
      .join("");
  }

  if (!folders.length && !(allowFiles && files.length)) {
    html += `<div class="empty-state" style="padding:18px;">${q ? "Không tìm thấy mục nào khớp từ khóa." : "Thư mục này đang trống."}</div>`;
  }

  listEl.innerHTML = html;
}

function confirmFolderSelection() {
  if (state.folderMode === "local") {
    const chosenFile = Boolean(state.folderSelectedFile);
    document.getElementById("jobSourceIsFile").value = chosenFile ? "1" : "0";
    document.getElementById("jobSourcePath").value = state.folderSelectedFile || state.folderCurrentPath;
  } else if (state.folderMode === "remote_src") {
    const chosenFile = Boolean(state.folderSelectedFile);
    document.getElementById("jobSourceIsFile").value = chosenFile ? "1" : "0";
    document.getElementById("jobRemoteSourcePath").value = state.folderSelectedFile || state.folderCurrentPath;
  } else {
    document.getElementById("jobDestPath").value = state.folderCurrentPath;
  }
  closeFolderPicker();
}

async function promptRemoteMkdir() {
  const folderName = prompt("Nhập tên thư mục mới muốn tạo trên Shared Drive:");
  if (!folderName || !folderName.trim()) return;
  const driveId = document.getElementById("jobSharedDrive").value;
  const newPath = state.folderCurrentPath ? `${state.folderCurrentPath}/${folderName.trim()}` : folderName.trim();
  try {
    const res = await api("/api/fs/remote/mkdir", {
      method: "POST",
      body: { shared_drive_id: driveId, path: newPath },
    });
    showToast(res.message, "success");
    await loadFolderLevel(newPath);
  } catch (err) {
    showToast(err.message, "error");
  }
}

// -------------------- Service Accounts --------------------

async function loadServiceAccounts() {
  const res = await api("/api/service-accounts");
  state.serviceAccounts = res.items || [];
  state.hostSaInfo = res.host_dir || null;
  renderHostSaControls();
  renderServiceAccounts();
}

function renderHostSaControls() {
  const hintEl = document.getElementById("hostSaStatusHint");
  const sel = document.getElementById("hostSaSubdirSelect");
  const info = state.hostSaInfo;
  if (!info || !info.mounted) {
    hintEl.textContent = "Chưa mount thư mục /host_sa (Cấu hình PI_SA_PATH trong config.env)";
    return;
  }
  const subCount = (info.subdirs || []).length;
  hintEl.textContent = `Đang có ${info.json_count_root} file .json ở thư mục gốc${subCount ? ` và ${subCount} thư mục con` : ""}`;

  const prevVal = sel.value;
  let opts = `<option value="">/host_sa (Thư mục gốc — ${info.json_count_root} file .json)</option>`;
  for (const sd of info.subdirs || []) {
    opts += `<option value="${escapeHtml(sd)}" ${sd === prevVal ? "selected" : ""}>/host_sa/${escapeHtml(sd)}</option>`;
  }
  sel.innerHTML = opts;
}

async function scanHostSaFolder() {
  const btn = document.getElementById("scanHostSaBtn");
  const subpath = document.getElementById("hostSaSubdirSelect").value;
  const recursive = document.getElementById("hostSaRecursive").checked;
  btn.disabled = true;
  try {
    const res = await api("/api/service-accounts/scan-host", {
      method: "POST",
      body: { subpath, recursive },
    });
    state.serviceAccounts = res.items || [];
    state.hostSaInfo = res.host_dir || null;
    renderHostSaControls();
    renderServiceAccounts();
    await loadDashboard();
    showToast(
      `Quét xong! Nạp mới ${res.imported} SA, cập nhật ${res.updated} SA (bỏ qua ${res.skipped} trùng/khác).`,
      "success"
    );
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
}

function renderServiceAccounts() {
  const box = document.getElementById("saTableContainer");
  if (!state.serviceAccounts.length) {
    box.innerHTML = `<div class="empty-state">Chưa có Service Account nào. Hãy kéo thả các file <span class="mono">.json</span> vào khung phía trên.</div>`;
    return;
  }

  box.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Tên / Project</th>
          <th>Email Service Account</th>
          <th>Trạng thái</th>
          <th>Hạn mức 24h gần nhất</th>
          <th>Tổng tích lũy</th>
          <th>Thao tác</th>
        </tr>
      </thead>
      <tbody>
        ${state.serviceAccounts
          .map((sa) => {
            let badge = `<span class="badge badge-ready">● Sẵn sàng</span>`;
            if (sa.status === "cooldown") badge = `<span class="badge badge-cooldown">⏳ Cooldown 24h</span>`;
            else if (sa.status === "disabled") badge = `<span class="badge badge-muted">Đã tắt</span>`;

            return `
            <tr>
              <td>
                <strong>${escapeHtml(sa.name)}</strong>
                <span class="badge badge-muted" style="margin-left:5px;">${sa.source === "host" ? "Trên Pi" : "Upload"}</span>
                <div class="hint">${escapeHtml(sa.project_id)}</div>
              </td>
              <td>
                <div class="mono">${escapeHtml(sa.client_email)}</div>
                ${sa.last_error ? `<div style="color:#f87171; font-size:11.5px; margin-top:3px;">⚠ ${escapeHtml(sa.last_error)}</div>` : ""}
              </td>
              <td>
                ${badge}
                ${sa.cooldown_until ? `<div class="hint">Mở lại: ${formatDateTime(sa.cooldown_until)}</div>` : ""}
              </td>
              <td style="min-width: 185px;">
                <div style="display:flex; justify-content:space-between; font-size:11.5px; margin-bottom:4px;">
                  <span>${formatBytes(sa.bytes_24h)} / ${formatBytes(sa.limit_bytes_24h)}</span>
                  <span>${sa.usage_percent_24h}%</span>
                </div>
                <div class="progress-track" style="height:7px;">
                  <div class="progress-fill ${sa.usage_percent_24h >= 85 ? "warn" : ""}" style="width:${sa.usage_percent_24h}%"></div>
                </div>
              </td>
              <td>${formatBytes(sa.total_bytes_uploaded)}</td>
              <td>
                <div class="btn-row">
                  <button class="btn btn-sm" onclick="toggleSa(${sa.id}, ${!sa.enabled})">${sa.enabled ? "Tắt" : "Bật"}</button>
                  ${
                    sa.cooldown_until || sa.last_error
                      ? `<button class="btn btn-sm btn-success" onclick="resetSingleCooldown(${sa.id})">Gỡ lỗi/Cooldown</button>`
                      : ""
                  }
                  <button class="btn btn-sm btn-danger" onclick="deleteSa(${sa.id})">Xóa</button>
                </div>
              </td>
            </tr>`;
          })
          .join("")}
      </tbody>
    </table>
  `;
}

async function handleSaFilesUpload(fileList) {
  if (!fileList || !fileList.length) return;
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f);
  try {
    const res = await api("/api/service-accounts/upload", { method: "POST", body: fd });
    showToast(`Đã thêm ${res.imported} SA mới, cập nhật ${res.updated} SA!`, "success");
    if (res.errors && res.errors.length) {
      showToast(res.errors[0], "error");
    }
    await refreshAll();
  } catch (err) {
    showToast(err.message, "error");
  }
}

const dropzone = document.getElementById("saDropzone");
const fileInput = document.getElementById("saFileInput");

fileInput.addEventListener("change", (e) => {
  handleSaFilesUpload(e.target.files);
  fileInput.value = "";
});

dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("dragover");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  handleSaFilesUpload(e.dataTransfer.files);
});

async function toggleSa(saId, enabled) {
  await api(`/api/service-accounts/${saId}`, { method: "PATCH", body: { enabled } });
  await refreshAll();
}

async function resetSingleCooldown(saId) {
  await api(`/api/service-accounts/${saId}/reset-cooldown`, { method: "POST" });
  showToast("Đã đặt lại trạng thái sẵn sàng cho SA.", "success");
  await refreshAll();
}

async function resetAllCooldowns() {
  await api("/api/service-accounts/reset-all-cooldowns", { method: "POST" });
  showToast("Đã gỡ Cooldown cho toàn bộ Service Account.", "success");
  await refreshAll();
}

async function deleteSa(saId) {
  if (!confirm("Xóa Service Account này khỏi hệ thống?")) return;
  await api(`/api/service-accounts/${saId}`, { method: "DELETE" });
  showToast("Đã xóa Service Account.", "info");
  await refreshAll();
}

async function copyAllSaEmails() {
  if (!state.serviceAccounts.length) {
    showToast("Chưa có Service Account nào để copy.", "error");
    return;
  }
  const emails = state.serviceAccounts.map((s) => s.client_email).join(", ");
  await navigator.clipboard.writeText(emails);
  showToast(`Đã copy ${state.serviceAccounts.length} email SA vào Clipboard! Bạn có thể dán thẳng vào Bộ nhớ dùng chung.`, "success");
}

// -------------------- Shared Drives --------------------

async function loadSharedDrives() {
  const res = await api("/api/shared-drives");
  state.sharedDrives = res.items || [];
  renderSharedDrives();
}

function renderSharedDrives() {
  const box = document.getElementById("drivesTableContainer");
  if (!state.sharedDrives.length) {
    box.innerHTML = `<div class="empty-state">Chưa có Bộ nhớ dùng chung nào. Hãy thêm email của Service Account vào Bộ nhớ dùng chung trên Google Drive, sau đó bấm <strong>🔍 Quét tự động từ Google Drive</strong>.</div>`;
    return;
  }

  box.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Tên Bộ nhớ dùng chung</th>
          <th>Team Drive ID</th>
          <th>Dung lượng &amp; Giới hạn 400.000 mục</th>
          <th>Cập nhật lúc</th>
          <th>Công cụ kiểm tra</th>
        </tr>
      </thead>
      <tbody>
        ${state.sharedDrives
          .map((d) => {
            let statsHtml = `<span class="hint">Chưa thống kê (Bấm 📊 Đếm file)</span>`;
            if (d.last_files_count !== null && d.last_files_count !== undefined) {
              const cnt = Number(d.last_files_count);
              const pct = Math.min(100, Number(((cnt / 400000) * 100).toFixed(1)));
              statsHtml = `
                <div style="min-width:190px;">
                  <div style="display:flex; justify-content:space-between; font-size:11.5px; margin-bottom:4px;">
                    <span><strong>${formatBytes(d.last_bytes_total || 0)}</strong> • ${cnt.toLocaleString("vi-VN")}/400k mục</span>
                    <span>${pct}%</span>
                  </div>
                  <div class="progress-track" style="height:7px;">
                    <div class="progress-fill ${pct >= 80 ? "warn" : ""}" style="width:${pct}%"></div>
                  </div>
                </div>`;
            }
            const isTeamDriveRoot = String(d.id || "").startsWith("0A") && d.id.length <= 25;
            const kindBadge = isTeamDriveRoot
              ? `<span class="badge badge-ready" style="margin-left:6px;">Shared Drive</span>`
              : `<span class="badge badge-running" style="margin-left:6px;">📁 Folder ID</span>`;
            return `
          <tr>
            <td>
              <strong>${isTeamDriveRoot ? "☁️" : "📁"} ${escapeHtml(d.name)}</strong> ${kindBadge}
              <div class="mono hint">${escapeHtml(d.discovered_by_sa)}</div>
            </td>
            <td class="mono">${escapeHtml(d.id)}</td>
            <td>${statsHtml}</td>
            <td>${formatDateTime(d.stats_checked_at || d.updated_at)}</td>
            <td>
              <div class="btn-row">
                <button class="btn btn-sm" onclick="checkDriveStats('${escapeJsArg(d.id)}', '${escapeJsArg(d.name)}')">📊 Đếm file</button>
                <button class="btn btn-sm btn-success" onclick="verifyPoolOnDrive('${escapeJsArg(d.id)}', '${escapeJsArg(d.name)}')">🛡 Kiểm tra SA</button>
                <button class="btn btn-sm btn-danger" onclick="deleteDrive('${escapeJsArg(d.id)}')">Xóa</button>
              </div>
            </td>
          </tr>`;
          })
          .join("")}
      </tbody>
    </table>
  `;
}

async function checkDriveStats(driveId, driveName) {
  showToast(`Đang thống kê số lượng file và dung lượng trên '${driveName}'...`, "info");
  try {
    const res = await api(`/api/shared-drives/${encodeURIComponent(driveId)}/stats`, { method: "POST" });
    showToast(
      `'${driveName}': ${formatBytes(res.bytes_total)} — ${res.files_count.toLocaleString("vi-VN")} / 400.000 mục (${res.items_percent}%)`,
      "success"
    );
    await loadSharedDrives();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function scanSharedDrives(insideModal = false) {
  const btn = document.getElementById("scanDrivesBtn");
  if (btn) btn.disabled = true;
  showToast("Đang kết nối Google Drive API để quét Bộ nhớ dùng chung...", "info");
  try {
    const res = await api("/api/shared-drives/scan", { method: "POST", body: {} });
    state.sharedDrives = res.items || [];
    renderSharedDrives();
    if (insideModal) populateDriveSelect();
    await loadDashboard();
    showToast(`Quét thành công! Tìm thấy ${res.discovered_count} Bộ nhớ dùng chung.`, "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

document.getElementById("manualDriveForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const id = document.getElementById("manualDriveId").value.trim();
  const name = document.getElementById("manualDriveName").value.trim();
  try {
    await api("/api/shared-drives/manual", { method: "POST", body: { id, name } });
    document.getElementById("manualDriveForm").reset();
    showToast("Đã lưu Bộ nhớ dùng chung!", "success");
    await refreshAll();
  } catch (err) {
    showToast(err.message, "error");
  }
});

async function deleteDrive(driveId) {
  if (!confirm("Xóa Bộ nhớ dùng chung này khỏi danh sách lưu?")) return;
  await api(`/api/shared-drives/${encodeURIComponent(driveId)}`, { method: "DELETE" });
  await refreshAll();
}

async function verifyPoolOnDrive(driveId, driveName) {
  const card = document.getElementById("verifyPoolCard");
  const container = document.getElementById("verifyPoolContainer");
  document.getElementById("verifyPoolTitle").textContent = `Đang kiểm tra quyền các SA trên '${driveName}'...`;
  card.style.display = "block";
  container.innerHTML = `<div class="empty-state">Đang kiểm tra từng Service Account với Google Drive...</div>`;

  try {
    const res = await api(`/api/shared-drives/${encodeURIComponent(driveId)}/verify-pool`, { method: "POST" });
    document.getElementById("verifyPoolTitle").textContent = `Kết quả trên '${driveName}': ${res.passed}/${res.total} SA hợp lệ`;
    container.innerHTML = `
      <table>
        <thead>
          <tr><th>Service Account</th><th>Kết quả</th><th>Chi tiết</th></tr>
        </thead>
        <tbody>
          ${res.results
            .map(
              (r) => `
            <tr>
              <td class="mono">${escapeHtml(r.client_email)}</td>
              <td>${r.ok ? '<span class="badge badge-success">✓ Hợp lệ</span>' : '<span class="badge badge-failed">✕ Thiếu quyền</span>'}</td>
              <td>${escapeHtml(r.message)}</td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    `;
    await loadServiceAccounts();
  } catch (err) {
    container.innerHTML = `<div class="empty-state" style="color:#f87171;">${escapeHtml(err.message)}</div>`;
  }
}

// -------------------- Runs & Settings --------------------

async function loadRuns() {
  const res = await api("/api/runs?limit=40");
  const items = res.items || [];
  const box = document.getElementById("runsTableContainer");

  if (!items.length) {
    box.innerHTML = `<div class="empty-state">Chưa có lịch sử phiên chạy nào.</div>`;
    return;
  }

  box.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Thời gian</th>
          <th>Tác vụ</th>
          <th>Kích hoạt</th>
          <th>Trạng thái</th>
          <th>Dung lượng</th>
          <th>Xoay vòng SA</th>
          <th>Nhật ký</th>
        </tr>
      </thead>
      <tbody>
        ${items
          .map(
            (r) => `
          <tr>
            <td>${formatDateTime(r.started_at)}</td>
            <td><strong>${escapeHtml(r.job_name)}</strong></td>
            <td><span class="badge badge-muted">${escapeHtml(r.trigger_type)}</span></td>
            <td>${statusBadgeHtml(r.status, r.status === "running")}</td>
            <td>${formatBytes(r.bytes_transferred)} (${r.files_transferred} file)</td>
            <td>${r.sa_rotations} lần (${(r.sa_used || []).length} SA)</td>
            <td><button class="btn btn-sm" onclick="openRunLog(${r.id})">Xem Log</button></td>
          </tr>`
          )
          .join("")}
      </tbody>
    </table>
  `;
}

async function openRunLog(runId) {
  try {
    const r = await api(`/api/runs/${runId}`);
    document.getElementById("logModalTitle").textContent = `Nhật ký: ${r.job_name} (#${r.id})`;
    document.getElementById("logModalMeta").textContent = `Bắt đầu: ${formatDateTime(r.started_at)} | Kết thúc: ${formatDateTime(
      r.finished_at
    )} | SA đã dùng: ${(r.sa_used || []).join(", ") || "—"}`;
    document.getElementById("logModalContent").textContent = r.log_text || r.error_message || "Không có dữ liệu log.";
    document.getElementById("logModal").classList.add("open");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function clearHistoryLogs() {
  if (!confirm("Xóa toàn bộ lịch sử chạy đã kết thúc?")) return;
  await api("/api/runs", { method: "DELETE" });
  await loadRuns();
  showToast("Đã dọn sạch lịch sử.", "success");
}

function markClearTelegramToken() {
  state.clearTgTokenPending = true;
  document.getElementById("setTgToken").value = "";
  document.getElementById("setTgToken").placeholder = "Sẽ xóa Token khi bấm Lưu cài đặt";
  document.getElementById("tgTokenMaskedBadge").textContent = "(Chờ xóa)";
  document.getElementById("clearTgTokenBtn").style.display = "none";
}

async function loadSettings() {
  const s = await api("/api/settings");
  state.clearTgTokenPending = false;
  document.getElementById("setSaLimitGb").value = s.sa_daily_limit_gb;
  document.getElementById("setSaCooldownHours").value = s.sa_cooldown_hours;
  document.getElementById("setSessionTimeout").value = s.session_timeout_minutes ?? 30;
  document.getElementById("setMaxConcurrentJobs").value = s.max_concurrent_jobs ?? 2;
  document.getElementById("setMaxHistoryRuns").value = s.max_history_runs ?? 200;
  document.getElementById("setTgEnabled").checked = s.telegram_enabled;
  document.getElementById("setTgToken").value = "";
  document.getElementById("setTgToken").placeholder = s.has_telegram_token
    ? `Đã lưu: ${s.telegram_bot_token_masked} (Nhập mới nếu muốn đổi)`
    : "123456789:ABCdefGHIjklMNO...";
  document.getElementById("tgTokenMaskedBadge").textContent = s.has_telegram_token
    ? `(Đang lưu: ${s.telegram_bot_token_masked})`
    : "";
  document.getElementById("clearTgTokenBtn").style.display = s.has_telegram_token ? "inline-flex" : "none";
  document.getElementById("setTgChatId").value = s.telegram_chat_id;
  document.getElementById("setNotifySuccess").checked = s.notify_on_success;
  document.getElementById("setNotifyRotation").checked = s.notify_on_rotation;
  document.getElementById("setNotifyError").checked = s.notify_on_error;
}

document.getElementById("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const typedToken = document.getElementById("setTgToken").value.trim();
  const payload = {
    sa_daily_limit_gb: Number(document.getElementById("setSaLimitGb").value || 720),
    sa_cooldown_hours: Number(document.getElementById("setSaCooldownHours").value || 24),
    session_timeout_minutes: Number(document.getElementById("setSessionTimeout").value || 30),
    max_concurrent_jobs: Number(document.getElementById("setMaxConcurrentJobs").value || 2),
    max_history_runs: Number(document.getElementById("setMaxHistoryRuns").value || 200),
    telegram_enabled: document.getElementById("setTgEnabled").checked,
    telegram_bot_token: typedToken,
    clear_telegram_token: state.clearTgTokenPending && !typedToken,
    telegram_chat_id: document.getElementById("setTgChatId").value.trim(),
    notify_on_success: document.getElementById("setNotifySuccess").checked,
    notify_on_rotation: document.getElementById("setNotifyRotation").checked,
    notify_on_error: document.getElementById("setNotifyError").checked,
  };
  try {
    await api("/api/settings", { method: "PUT", body: payload });
    showToast("Đã lưu cài đặt hệ thống!", "success");
    await loadSettings();
    await syncSessionStatus();
    await loadDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
});

async function testTelegram() {
  const bot_token = document.getElementById("setTgToken").value.trim();
  const chat_id = document.getElementById("setTgChatId").value.trim();
  try {
    const res = await api("/api/settings/test-telegram", { method: "POST", body: { bot_token, chat_id } });
    showToast(res.message, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

checkAuthAndBoot();
