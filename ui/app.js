/* ============================================================
   TailGlass — Liquid Glass Frontend Controller
   ============================================================ */

(() => {
  "use strict";

  const BUFFER_STEPS = [
    256 * 1024 * 1024,
    512 * 1024 * 1024,
    1024 * 1024 * 1024,
    2 * 1024 * 1024 * 1024,
    4 * 1024 * 1024 * 1024,
    8 * 1024 * 1024 * 1024,
  ];

  const state = {
    apiReady: false,
    currentArchive: "",
    currentDest: "",
    currentPlan: null,
    pollTimer: null,
    toastTimer: null,
    theme: localStorage.getItem("tailglass-theme") || "obsidian",
  };

  const $ = (id) => document.getElementById(id);

  function fmtBytes(n) {
    if (n === null || n === undefined || Number.isNaN(n)) return "0 B";
    const sign = n < 0 ? "-" : "";
    let v = Math.abs(n);
    const units = ["B", "KB", "MB", "GB", "TB"];
    for (let i = 0; i < units.length; i++) {
      if (v < 1024 || i === units.length - 1) {
        if (i === 0) return `${sign}${Math.round(v)} B`;
        return `${sign}${v < 10 ? v.toFixed(2) : v.toFixed(1)} ${units[i]}`;
      }
      v /= 1024;
    }
    return `${sign}${v.toFixed(1)} TB`;
  }

  function fmtDuration(sec) {
    if (sec === null || sec === undefined || !Number.isFinite(sec) || sec < 0) return "—";
    const s = Math.floor(sec);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
    return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  }

  function toast(msg, isErr = false) {
    const el = $("toast");
    el.textContent = msg;
    el.className = isErr ? "toast err" : "toast";
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), isErr ? 5200 : 3200);
  }

  function showView(name) {
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    $(`view-${name}`).classList.add("active");
  }

  function getApi() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  /* ---------- Fluid Liquid-Glass Ambient Canvas ---------- */
  const canvas = $("ambient-canvas");
  const ctx = canvas.getContext("2d");
  let blobs = [];
  let pointerX = 0.5;
  let pointerY = 0.5;

  function themePalette() {
    const cs = getComputedStyle(document.documentElement);
    return {
      bg: cs.getPropertyValue("--bg-base").trim() || "#060a14",
      colors: [
        cs.getPropertyValue("--blob-1").trim() || "rgba(56,189,248,0.5)",
        cs.getPropertyValue("--blob-2").trim() || "rgba(139,92,246,0.5)",
        cs.getPropertyValue("--blob-3").trim() || "rgba(20,184,166,0.42)",
        cs.getPropertyValue("--blob-4").trim() || "rgba(236,72,153,0.28)",
      ],
    };
  }

  function initBlobs() {
    blobs = [
      { x: 0.2, y: 0.24, r: 0.44, vx: 0.00018, vy: 0.00013, ph: 0.4 },
      { x: 0.82, y: 0.28, r: 0.42, vx: -0.00014, vy: 0.00016, ph: 1.9 },
      { x: 0.48, y: 0.82, r: 0.48, vx: 0.00011, vy: -0.00012, ph: 3.1 },
      { x: 0.72, y: 0.7, r: 0.34, vx: -0.00016, vy: -0.0001, ph: 4.5 },
    ];
  }

  function resizeCanvas() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, window.innerWidth * dpr);
    canvas.height = Math.max(1, window.innerHeight * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function drawAmbient(ts) {
    const w = window.innerWidth;
    const h = window.innerHeight;
    const pal = themePalette();

    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, w, h);

    // Organic drifting caustic gradients
    const t = ts * 0.00035;
    blobs.forEach((b, i) => {
      const cx = (b.x + Math.sin(t + b.ph) * 0.14 + (pointerX - 0.5) * 0.06 * (i % 2 ? -1 : 1)) * w;
      const cy = (b.y + Math.cos(t * 0.87 + b.ph) * 0.13 + (pointerY - 0.5) * 0.05) * h;
      const rad = Math.max(w, h) * b.r;
      const g = ctx.createRadialGradient(cx, cy, rad * 0.05, cx, cy, rad);
      g.addColorStop(0, pal.colors[i]);
      g.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, w, h);
    });

    // Subtle specular liquid ribbon across backdrop for rich glass refraction
    ctx.save();
    ctx.globalAlpha = state.theme === "glacier" ? 0.28 : 0.13;
    ctx.beginPath();
    const ribY = h * 0.42 + Math.sin(t * 1.1) * 40;
    ctx.moveTo(-40, ribY);
    ctx.bezierCurveTo(w * 0.3, ribY - 120, w * 0.68, ribY + 130, w + 40, ribY - 30);
    ctx.lineWidth = 72;
    ctx.strokeStyle = "rgba(255,255,255,0.6)";
    ctx.filter = "blur(46px)";
    ctx.stroke();
    ctx.restore();

    requestAnimationFrame(drawAmbient);
  }

  /* ---------- Cursor-tracking Specular Glass Sheen ---------- */
  document.addEventListener("pointermove", (e) => {
    pointerX = e.clientX / Math.max(1, window.innerWidth);
    pointerY = e.clientY / Math.max(1, window.innerHeight);
    document.querySelectorAll("[data-sheen]").forEach((el) => {
      const r = el.getBoundingClientRect();
      el.style.setProperty("--mx", `${e.clientX - r.left}px`);
      el.style.setProperty("--my", `${e.clientY - r.top}px`);
    });
  });

  /* ---------- Theme Switcher ---------- */
  function applyTheme(theme) {
    state.theme = theme;
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("tailglass-theme", theme);
    document.querySelectorAll("[data-theme-btn]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.themeBtn === theme);
    });
    if (state.currentPlan) {
      renderMeltChart(state.currentPlan);
    }
  }

  document.querySelectorAll("[data-theme-btn]").forEach((btn) => {
    btn.addEventListener("click", () => applyTheme(btn.dataset.themeBtn));
  });

  /* ---------- Drives & Saved Sessions ---------- */
  async function refreshDrives() {
    const api = getApi();
    if (!api) return;
    try {
      const drives = await api.list_drives();
      const strip = $("drive-strip");
      strip.innerHTML = "";
      drives.forEach((d) => {
        const usedPct = d.total > 0 ? Math.min(100, Math.round((d.used / d.total) * 100)) : 0;
        const pill = document.createElement("div");
        pill.className = "drive-pill";
        pill.innerHTML = `
          <strong>${d.root.replace("\\", "")}</strong>
          <div class="drive-mini-bar"><div class="drive-mini-fill ${usedPct > 88 ? "warn" : ""}" style="width:${usedPct}%"></div></div>
          <span>${fmtBytes(d.free)} free</span>
          <span class="muted">${d.fs_name}</span>
        `;
        strip.appendChild(pill);
      });
    } catch (_) {}
  }

  async function refreshSavedSessions() {
    const api = getApi();
    if (!api) return;
    try {
      const sessions = await api.list_sessions();
      const wrap = $("saved-sessions-wrap");
      const list = $("saved-sessions-list");
      const btnResume = $("btn-browse-session");
      if (!sessions || sessions.length === 0) {
        wrap.classList.add("hidden");
        btnResume.classList.add("hidden");
        return;
      }
      wrap.classList.remove("hidden");
      btnResume.classList.remove("hidden");
      list.innerHTML = "";
      sessions.slice(0, 3).forEach((s) => {
        const pill = document.createElement("button");
        pill.className = "session-pill";
        pill.innerHTML = `
          <div style="text-align:left;min-width:0;">
            <strong>${escapeHtml(s.archive_name)}</strong>
            <span>${s.format.toUpperCase()} · ${s.total_entries} entries</span>
          </div>
          <span class="mini-chip">Resume</span>
        `;
        pill.addEventListener("click", () => inspectArchive(s.state_path));
        list.appendChild(pill);
      });
    } catch (_) {}
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  /* ---------- Pre-flight Planner ---------- */
  async function inspectArchive(archivePath, destDir = null) {
    const api = getApi();
    if (!api) {
      toast("Desktop backend is still initializing…");
      return;
    }
    const bufIdx = Number($("buffer-slider").value);
    const safetyBuf = BUFFER_STEPS[bufIdx] || BUFFER_STEPS[2];

    $("loading-title").textContent = "Scanning archive tail…";
    $("loading-sub").textContent = "Indexing entries & simulating peak disk footprint";
    showView("loading");

    try {
      const res = await api.inspect_archive(archivePath, destDir, safetyBuf);
      if (!res.ok) {
        showView("drop");
        toast(res.error || "Could not inspect archive.", true);
        return;
      }
      state.currentArchive = res.plan.primary_archive;
      state.currentDest = res.plan.dest_dir;
      state.currentPlan = res.plan;
      renderPlan(res.plan);
      showView("plan");
    } catch (err) {
      showView("drop");
      toast(String(err), true);
    }
  }

  function renderPlan(plan) {
    const badge = plan.format === "zip" ? (plan.is_zip64 ? "ZIP64" : "ZIP") : "TAR";
    $("plan-format-badge").textContent = plan.volume_count > 1 ? `${badge} ×${plan.volume_count}` : badge;
    $("plan-archive-name").textContent = plan.archive_name;

    const methods = Object.keys(plan.methods_used || {}).join(", ") || badge;
    const entryCount = plan.mode === "resume"
      ? `${plan.remaining_entries.toLocaleString()} left of ${plan.total_entries.toLocaleString()} entries`
      : `${plan.total_entries.toLocaleString()} entries`;
    $("plan-archive-sub").textContent = `${fmtBytes(plan.current_physical_size)} on disk · ${entryCount} · ${methods}`;

    const modePill = $("plan-mode-pill");
    if (plan.mode === "resume") {
      modePill.classList.remove("hidden");
      modePill.textContent = "Resumable Session";
      $("btn-start-label").textContent = "Resume Extraction";
      $("btn-plan-rebuild").classList.toggle("hidden", !plan.can_rebuild_zip);
      $("confirm-consume").classList.add("hidden");
    } else {
      modePill.classList.add("hidden");
      $("btn-start-label").textContent = "Extract In-Place";
      $("btn-plan-rebuild").classList.add("hidden");
      $("confirm-consume").classList.remove("hidden");
    }

    $("plan-req-tg").textContent = fmtBytes(plan.required_tailglass);
    $("plan-std-label").textContent = fmtBytes(plan.standard_required);
    $("plan-tg-label").textContent = fmtBytes(plan.required_tailglass);

    if (plan.same_volume) {
      $("plan-saved-pill").textContent = `Saves ${fmtBytes(plan.saved_bytes)}`;
      $("plan-saved-pill").classList.remove("hidden");
    } else {
      $("plan-saved-pill").textContent = `Frees ${fmtBytes(plan.current_physical_size)} on ${plan.src_disk.root.replace("\\", "")}`;
    }

    const maxBar = Math.max(1, plan.standard_required, plan.required_tailglass);
    $("bar-std").style.width = `${Math.min(100, (plan.standard_required / maxBar) * 100)}%`;
    $("bar-tg").style.width = `${Math.max(4, Math.min(100, (plan.required_tailglass / maxBar) * 100))}%`;

    const fit = $("plan-fit-badge");
    if (plan.can_fit) {
      fit.className = "fit-pill ok";
      fit.textContent = plan.can_fit_standard ? "Fits comfortably" : "Saved by Reverse-Tail!";
    } else {
      fit.className = "fit-pill bad";
      fit.textContent = `Short by ${fmtBytes(plan.required_tailglass - plan.dest_disk.free)}`;
    }

    $("plan-dest-path").textContent = plan.dest_dir;
    $("plan-dest-path").title = plan.dest_dir;
    $("plan-drive-info").textContent = `${plan.dest_disk.root} ${plan.dest_disk.fs_name} · ${fmtBytes(plan.dest_disk.free)} free`;
    $("plan-vol-chip").textContent = plan.same_volume ? "Same Drive" : "Cross-Drive";

    const bufIdx = Number($("buffer-slider").value);
    $("buffer-val").textContent = fmtBytes(BUFFER_STEPS[bufIdx] || plan.safety_buffer);

    // Bottleneck / read-only / space warning strip
    const notice = $("plan-notice");
    const noticeText = $("plan-notice-text");
    if (!plan.can_fit) {
      notice.className = "notice-strip danger";
      noticeText.textContent = `Not enough free space on ${plan.dest_disk.root}. Lower the safety buffer or free ${fmtBytes(plan.required_tailglass - plan.dest_disk.free)} before starting.`;
    } else if (plan.read_only_warning) {
      notice.className = "notice-strip";
      noticeText.textContent = "Archive is marked read-only — TailGlass will clear the read-only flag when starting so it can truncate the tail.";
    } else if (plan.peak_entry_name && plan.peak_entry_size > 256 * 1024 * 1024) {
      notice.className = "notice-strip info";
      noticeText.textContent = `Largest entry ${plan.peak_entry_name} (${fmtBytes(plan.peak_entry_size)}) sets the peak extra-space requirement before its bytes can be truncated.`;
    } else {
      notice.className = "notice-strip info";
      noticeText.textContent = "Original archive is consumed from the tail backward. Keep power connected — or pause anytime with crash-safe resume.";
    }

    // Top files
    const topEl = $("top-files-list");
    topEl.innerHTML = "";
    (plan.top_files || []).forEach((f) => {
      const row = document.createElement("div");
      row.className = "top-file-row";
      row.innerHTML = `<span class="tf-name" title="${escapeHtml(f.name)}">${escapeHtml(f.name)}</span><strong>${fmtBytes(f.uncompressed_size)}</strong>`;
      topEl.appendChild(row);
    });

    renderMeltChart(plan);
    updateStartButtonState();
  }

  function updateStartButtonState() {
    if (!state.currentPlan) return;
    const isResume = state.currentPlan.mode === "resume";
    const confirmed = isResume || $("chk-understand").checked;
    $("btn-start").disabled = !(confirmed && state.currentPlan.can_fit);
  }

  function renderMeltChart(plan) {
    const svg = $("melt-chart");
    const pts = plan.curve || [];
    if (pts.length < 2) {
      svg.innerHTML = "";
      return;
    }
    const W = 560;
    const H = 150;
    const padX = 8;
    const padTop = 14;
    const padBot = 20;
    const innerW = W - padX * 2;
    const innerH = H - padTop - padBot;

    const maxY = Math.max(
      1,
      ...pts.map((p) => p.archive_bytes),
      ...pts.map((p) => p.extracted_bytes)
    );

    const xOf = (p) => padX + (p.pct / 100) * innerW;
    const yOf = (val) => padTop + innerH - (val / maxY) * innerH;

    const arcLine = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p).toFixed(1)},${yOf(p.archive_bytes).toFixed(1)}`).join(" ");
    const arcArea = `${arcLine} L${xOf(pts[pts.length - 1]).toFixed(1)},${(padTop + innerH).toFixed(1)} L${xOf(pts[0]).toFixed(1)},${(padTop + innerH).toFixed(1)} Z`;

    const extLine = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p).toFixed(1)},${yOf(p.extracted_bytes).toFixed(1)}`).join(" ");
    const extArea = `${extLine} L${xOf(pts[pts.length - 1]).toFixed(1)},${(padTop + innerH).toFixed(1)} L${xOf(pts[0]).toFixed(1)},${(padTop + innerH).toFixed(1)} Z`;

    const gridColor = state.theme === "glacier" ? "rgba(15,23,42,0.18)" : "rgba(255,255,255,0.09)";
    const labelColor = state.theme === "glacier" ? "rgba(15,23,42,0.72)" : "rgba(255,255,255,0.48)";

    svg.innerHTML = `
      <line x1="${padX}" y1="${padTop + innerH}" x2="${W - padX}" y2="${padTop + innerH}" stroke="${gridColor}" stroke-width="1"/>
      <line x1="${padX}" y1="${padTop + innerH * 0.5}" x2="${W - padX}" y2="${padTop + innerH * 0.5}" stroke="${gridColor}" stroke-dasharray="4 4" stroke-width="1"/>
      <path d="${arcArea}" fill="url(#chartArcFill)"/>
      <path d="${extArea}" fill="url(#chartExtFill)"/>
      <path d="${arcLine}" fill="none" stroke="url(#chartArcGrad)" stroke-width="2.6" stroke-linejoin="round"/>
      <path d="${extLine}" fill="none" stroke="url(#chartExtGrad)" stroke-width="2.6" stroke-linejoin="round"/>
      <text x="${padX}" y="${H - 4}" fill="${labelColor}" font-size="10">0%</text>
      <text x="${W / 2 - 12}" y="${H - 4}" fill="${labelColor}" font-size="10">50%</text>
      <text x="${W - padX - 28}" y="${H - 4}" fill="${labelColor}" font-size="10">100%</text>
    `;
  }

  /* ---------- Extraction Polling & Live UI ---------- */
  function startPolling() {
    stopPolling();
    pollOnce();
    state.pollTimer = setInterval(pollOnce, 120);
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function pollOnce() {
    const api = getApi();
    if (!api) return;
    try {
      const s = await api.get_status();
      renderLiveStatus(s);
      if (["completed", "paused", "error", "idle"].includes(s.phase)) {
        stopPolling();
        refreshDrives();
        refreshSavedSessions();
      }
    } catch (_) {}
  }

  function renderLiveStatus(s) {
    $("live-archive-name").textContent = s.archive_name || state.currentArchive;
    $("live-pct").textContent = `${(s.progress_pct || 0).toFixed(1)}%`;
    $("live-eta").textContent =
      s.phase === "completed" ? "Finished" :
      s.eta_sec !== null && s.eta_sec !== undefined ? `ETA ${fmtDuration(s.eta_sec)}` :
      s.phase === "paused" ? "Paused" : "Estimating…";

    const dot = $("live-phase-dot");
    const phaseLabel = $("live-phase-label");
    dot.className = `pulse-dot ${s.phase}`;
    const labels = {
      preparing: "Preparing Journal…",
      running: "Melting Archive Tail",
      pausing: "Flushing Safe Checkpoint…",
      paused: "Paused Safely",
      rebuilding: "Rebuilding ZIP Directory…",
      completed: "Extraction Complete",
      error: "Stopped Safely",
    };
    phaseLabel.textContent = labels[s.phase] || s.phase;

    const origArch = Math.max(1, s.original_archive_size || 1);
    const totalUncomp = Math.max(1, s.total_uncompressed || 1);
    const extFrac = Math.min(100, (s.extracted_bytes / totalUncomp) * 100);
    const archFrac = Math.min(100, (s.archive_remaining_bytes / origArch) * 100);

    // Keep bars gracefully proportional in the dual opposing track
    const extBarPct = Math.min(98, extFrac * 0.49 + (s.phase === "completed" ? 49 : 0));
    const archBarPct = Math.max(0, archFrac * 0.49);
    $("liquid-extracted").style.width = `${s.phase === "completed" ? 99 : Math.max(0.5, extBarPct)}%`;
    $("liquid-archive").style.width = `${s.phase === "completed" ? 0 : archBarPct}%`;

    $("live-extracted-sub").textContent = `${fmtBytes(s.extracted_bytes)} extracted`;
    $("live-remaining-sub").textContent = `${fmtBytes(s.archive_remaining_bytes)} remaining`;
    $("live-current-file").textContent =
      s.phase === "completed" ? `Saved to ${s.dest_dir}` :
      s.current_file || s.message || "Working…";

    $("tile-freed").textContent = fmtBytes(s.freed_bytes);
    $("tile-vols").textContent =
      s.volume_count > 1 ? `${s.volumes_deleted} / ${s.volume_count} parts deleted` :
      (s.phase === "completed" ? "Archive deleted" : "Tail shrinking live");
    $("tile-rem").textContent = fmtBytes(s.archive_remaining_bytes);
    $("tile-orig").textContent = `of ${fmtBytes(s.original_archive_size)}`;
    $("tile-speed").textContent = `${fmtBytes(s.speed_bps || 0)}/s`;
    $("tile-files").textContent = `${(s.extracted_files || 0).toLocaleString()} / ${(s.total_files || 0).toLocaleString()} files`;
    $("tile-free").textContent = fmtBytes(s.dest_free_bytes || 0);
    $("tile-elapsed").textContent = `${fmtDuration(s.elapsed_sec)} elapsed`;

    // Message / error banner
    const banner = $("live-message-banner");
    const bannerText = $("live-message-text");
    if (s.error) {
      banner.className = "notice-strip danger";
      bannerText.textContent = s.error;
    } else if (s.phase === "paused" || s.phase === "completed") {
      banner.className = "notice-strip info";
      bannerText.textContent = s.message || "";
    } else {
      banner.classList.add("hidden");
    }

    // Action buttons visibility
    const isRunning = s.phase === "running" || s.phase === "preparing" || s.phase === "pausing";
    $("btn-pause").classList.toggle("hidden", !isRunning);
    $("btn-pause").disabled = s.phase === "pausing";
    $("btn-resume").classList.toggle("hidden", !["paused", "error"].includes(s.phase));
    $("btn-rebuild").classList.toggle("hidden", !( ["paused", "error"].includes(s.phase) && s.can_rebuild_zip ));
    $("btn-open-dest").classList.toggle("hidden", s.phase !== "completed");
    $("btn-done-home").classList.toggle("hidden", !["completed", "paused", "error"].includes(s.phase));

    // Update log drawer
    if (s.logs && s.logs.length) {
      const logList = $("log-list");
      logList.innerHTML = "";
      [...s.logs].reverse().forEach((entry) => {
        const div = document.createElement("div");
        div.className = `log-item ${entry.level}`;
        div.innerHTML = `<time>${escapeHtml(entry.ts)}</time>${escapeHtml(entry.text)}`;
        logList.appendChild(div);
      });
    }
  }

  /* ---------- Event Wiring ---------- */
  $("btn-browse-archive").addEventListener("click", async () => {
    const api = getApi();
    if (!api) return;
    const path = await api.pick_archive();
    if (path) inspectArchive(path);
  });

  $("btn-browse-session").addEventListener("click", async () => {
    const api = getApi();
    if (!api) return;
    const path = await api.pick_session();
    if (path) inspectArchive(path);
  });

  $("btn-browse-dest").addEventListener("click", async () => {
    const api = getApi();
    if (!api || !state.currentArchive) return;
    const folder = await api.pick_folder(state.currentDest);
    if (folder) inspectArchive(state.currentArchive, folder);
  });

  $("btn-plan-back").addEventListener("click", () => {
    state.currentPlan = null;
    showView("drop");
    refreshSavedSessions();
  });

  $("buffer-slider").addEventListener("input", () => {
    const buf = BUFFER_STEPS[Number($("buffer-slider").value)];
    $("buffer-val").textContent = fmtBytes(buf);
  });

  $("buffer-slider").addEventListener("change", () => {
    if (state.currentArchive) inspectArchive(state.currentArchive, state.currentDest);
  });

  $("chk-understand").addEventListener("change", updateStartButtonState);

  $("btn-start").addEventListener("click", async () => {
    const api = getApi();
    if (!api || !state.currentPlan) return;
    const buf = BUFFER_STEPS[Number($("buffer-slider").value)];
    const res = await api.start_extraction(state.currentArchive, state.currentDest, buf);
    if (!res.ok) {
      toast(res.error || "Could not start extraction.", true);
      return;
    }
    showView("extract");
    startPolling();
  });

  $("btn-plan-rebuild").addEventListener("click", async () => {
    const api = getApi();
    if (!api || !state.currentArchive) return;
    const res = await api.rebuild_zip(state.currentArchive);
    if (res.ok) {
      toast(res.message);
      showView("drop");
      refreshSavedSessions();
      refreshDrives();
    } else {
      toast(res.error, true);
    }
  });

  $("btn-pause").addEventListener("click", async () => {
    const api = getApi();
    if (api) await api.pause_extraction();
  });

  $("btn-resume").addEventListener("click", async () => {
    const api = getApi();
    if (!api || !state.currentArchive) return;
    const buf = BUFFER_STEPS[Number($("buffer-slider").value)];
    const res = await api.start_extraction(state.currentArchive, state.currentDest, buf);
    if (res.ok) startPolling();
    else toast(res.error, true);
  });

  $("btn-rebuild").addEventListener("click", async () => {
    const api = getApi();
    if (!api || !state.currentArchive) return;
    const res = await api.rebuild_zip(state.currentArchive);
    if (res.ok) {
      toast(res.message);
      showView("drop");
      refreshSavedSessions();
      refreshDrives();
    } else {
      toast(res.error, true);
    }
  });

  $("btn-open-dest").addEventListener("click", async () => {
    const api = getApi();
    if (api && state.currentDest) await api.open_folder(state.currentDest);
  });

  $("btn-done-home").addEventListener("click", () => {
    stopPolling();
    showView("drop");
    refreshSavedSessions();
    refreshDrives();
  });

  // Drawers & Modals
  $("btn-logs-toggle").addEventListener("click", () => $("log-drawer").classList.toggle("hidden"));
  $("btn-close-logs").addEventListener("click", () => $("log-drawer").classList.add("hidden"));
  $("btn-info").addEventListener("click", () => $("modal-info").classList.remove("hidden"));
  $("btn-close-info").addEventListener("click", () => $("modal-info").classList.add("hidden"));
  $("modal-info").addEventListener("click", (e) => {
    if (e.target === $("modal-info")) $("modal-info").classList.add("hidden");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      $("modal-info").classList.add("hidden");
      $("log-drawer").classList.add("hidden");
    }
  });

  // Window controls
  $("win-min").addEventListener("click", () => getApi()?.win_minimize());
  $("win-max").addEventListener("click", () => getApi()?.win_toggle_maximize());
  $("win-close").addEventListener("click", () => getApi()?.win_close());

  // Drag-and-drop visual overlay (real file path is captured by pywebview DOM hook)
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    e.preventDefault();
    dragDepth++;
    $("drag-overlay").classList.remove("hidden");
  });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("drag-overlay").classList.add("hidden");
  });
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    $("drag-overlay").classList.add("hidden");
  });

  // Called by Python pywebview DOM drop hook with full native filesystem path
  window.__tailglassHandleDrop = (fullPath) => {
    dragDepth = 0;
    $("drag-overlay").classList.add("hidden");
    if (fullPath) inspectArchive(fullPath);
  };

  /* ---------- Boot ---------- */
  applyTheme(state.theme);
  initBlobs();
  resizeCanvas();
  window.addEventListener("resize", resizeCanvas);
  requestAnimationFrame(drawAmbient);

  window.addEventListener("pywebviewready", async () => {
    state.apiReady = true;
    await refreshDrives();
    await refreshSavedSessions();
    setInterval(refreshDrives, 10000);
  });

  // Also check if pywebview injected before listener attached
  if (window.pywebview && window.pywebview.api) {
    state.apiReady = true;
    refreshDrives();
    refreshSavedSessions();
  }
})();
