/* Cutroom Studio Bootstrap, Native Splitters, Project Switcher & Keyboard Shortcuts */
import { api } from "./api.js";
import {
  handleFileUploads,
  importSelectedFsFiles,
  openExportModal,
  openHistoryModal,
  openSettingsModal,
  renderLeftDock,
  renderRightDock,
  saveSettingsFromModal,
  triggerExportRender,
} from "./panels.js";
import { player } from "./player.js";
import { clipById, escapeHtml, notify, setProject, showToast, state, subscribe } from "./state.js";
import { initTimelineInteractions, renderTimeline, updatePlayheadVisual } from "./timeline.js";

// Detect Electron Desktop shell for native macOS traffic-light titlebar padding
if (window.cutroomDesktop?.isDesktop) {
  document.body.classList.add("is-electron");
  if (window.cutroomDesktop.platform === "darwin") {
    document.body.classList.add("is-mac");
  }
}

function renderTopBar() {
  const proj = state.project;
  const select = document.getElementById("projectSelect");
  select.innerHTML =
    state.projectsList.length > 0
      ? state.projectsList
          .map(
            (p) =>
              `<option value="${p.id}" ${proj?.id === p.id ? "selected" : ""}>${escapeHtml(p.name)}</option>`
          )
          .join("")
      : `<option value="">No Projects</option>`;

  // Aspect ratio segmented state
  const ratio = proj?.settings?.aspect_ratio || "9:16";
  document.querySelectorAll("#aspectSegmented button").forEach((b) => {
    b.classList.toggle("active", b.dataset.aspect === ratio);
  });

  // Pacing segmented state
  const pacing = proj?.settings?.pacing || "snappy";
  document.querySelectorAll("#pacingSegmented button").forEach((b) => {
    b.classList.toggle("active", b.dataset.pacing === pacing);
  });

  // GPU badge
  const gpu = state.system?.gpu;
  const gpuDot = document.getElementById("gpuDot");
  const gpuLabel = document.getElementById("gpuLabel");
  if (gpu) {
    gpuDot.className = `status-dot ${gpu.accelerated ? "status-dot--gpu" : ""}`;
    if (gpu.backend === "videotoolbox") gpuLabel.textContent = "GPU · VideoToolbox";
    else if (gpu.backend === "nvenc") gpuLabel.textContent = `GPU · ${gpu.gpu_name.replace(" (NVENC)", "")}`;
    else gpuLabel.textContent = "CPU · x264";
    document.getElementById("gpuChip").title = `Hardware acceleration: ${gpu.gpu_name}`;
  }

  // Undo / Redo / Revision Pill
  const revIdx = proj?.current_revision_index ?? -1;
  const revs = proj?.revisions || [];
  document.getElementById("btnUndo").disabled = revIdx <= 0;
  document.getElementById("btnRedo").disabled = revIdx < 0 || revIdx >= revs.length - 1;
  document.getElementById("revLabel").textContent = revs[revIdx] ? `v${revs[revIdx].version}` : "v0";

  // Sign Out button visibility when CUTROOM_PASSWORD is set
  const logoutBtn = document.getElementById("btnLogout");
  if (logoutBtn) logoutBtn.style.display = state.system?.auth_enabled ? "inline-flex" : "none";

  // Left/Right tab active pills
  document.querySelectorAll("#leftTabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.leftTab));
  document.querySelectorAll("#rightTabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.rightTab));
}

function renderAll(reason) {
  if (reason === "playhead") {
    updatePlayheadVisual();
    return;
  }
  renderTopBar();
  renderLeftDock();
  renderRightDock();
  renderTimeline();
  if (reason !== "selection") {
    player.syncStage(true);
  }
}

subscribe(renderAll);

async function refreshProjectsList() {
  const data = await api.listProjects();
  state.projectsList = data.projects || [];
}

async function openProject(id) {
  player.pause();
  const data = await api.getProject(id);
  state.playhead = 0;
  state.selectedClipId = null;
  state.selectedBeatId = null;
  state.inSec = null;
  state.outSec = null;
  await refreshProjectsList();
  setProject(data.project);
}

async function loadTradesDemo() {
  const btn = document.getElementById("btnLoadDemo");
  btn.disabled = true;
  showToast("Building real multi-house TRADES demo (FFmpeg + acoustic sync)…");
  try {
    const res = await api.loadTradesDemo();
    await refreshProjectsList();
    state.leftTab = "script";
    state.scriptMode = "beats";
    state.rightTab = "director";
    state.playhead = 0;
    setProject(res.project);
    showToast("TRADES Demo ready — press Space to play or click any beat to swap takes!");
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function undoRevision() {
  const proj = state.project;
  if (!proj || proj.current_revision_index <= 0) return;
  try {
    const res = await api.restoreRevision(proj.id, proj.current_revision_index - 1);
    setProject(res.project);
    player.syncStage(true);
    showToast("Undid last edit");
  } catch (err) {
    showToast(err.message, true);
  }
}

async function redoRevision() {
  const proj = state.project;
  if (!proj || proj.current_revision_index >= (proj.revisions?.length || 0) - 1) return;
  try {
    const res = await api.restoreRevision(proj.id, proj.current_revision_index + 1);
    setProject(res.project);
    player.syncStage(true);
    showToast("Redid edit");
  } catch (err) {
    showToast(err.message, true);
  }
}

window.cutroomUndo = undoRevision;

function initSplitters() {
  const rootStyle = document.documentElement.style;
  const attachCol = (elId, varName, invert = false) => {
    const el = document.getElementById(elId);
    if (!el) return;
    el.addEventListener("pointerdown", (e) => {
      el.classList.add("dragging");
      el.setPointerCapture(e.pointerId);
      const startX = e.clientX;
      const startW = parseInt(getComputedStyle(document.documentElement).getPropertyValue(varName), 10) || 330;
      const onMove = (ev) => {
        const delta = invert ? startX - ev.clientX : ev.clientX - startX;
        const clamped = Math.max(240, Math.min(520, startW + delta));
        rootStyle.setProperty(varName, `${clamped}px`);
      };
      const onUp = () => {
        el.classList.remove("dragging");
        el.removeEventListener("pointermove", onMove);
        el.removeEventListener("pointerup", onUp);
      };
      el.addEventListener("pointermove", onMove);
      el.addEventListener("pointerup", onUp);
    });
  };
  attachCol("splitLeft", "--left-w", false);
  attachCol("splitRight", "--right-w", true);

  const tlSplit = document.getElementById("splitTimeline");
  tlSplit?.addEventListener("pointerdown", (e) => {
    tlSplit.classList.add("dragging");
    tlSplit.setPointerCapture(e.pointerId);
    const startY = e.clientY;
    const startH = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--timeline-h"), 10) || 278;
    const onMove = (ev) => {
      const clamped = Math.max(175, Math.min(window.innerHeight * 0.56, startH + (startY - ev.clientY)));
      rootStyle.setProperty("--timeline-h", `${Math.round(clamped)}px`);
    };
    const onUp = () => {
      tlSplit.classList.remove("dragging");
      tlSplit.removeEventListener("pointermove", onMove);
      tlSplit.removeEventListener("pointerup", onUp);
    };
    tlSplit.addEventListener("pointermove", onMove);
    tlSplit.addEventListener("pointerup", onUp);
  });
}

function bindEvents() {
  // Tabs
  document.querySelectorAll("#leftTabs button").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.leftTab = btn.dataset.tab;
      notify("tabs");
    })
  );
  document.querySelectorAll("#rightTabs button").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.rightTab = btn.dataset.tab;
      notify("tabs");
    })
  );

  // Project Switcher & Creation
  document.getElementById("projectSelect")?.addEventListener("change", (e) => {
    if (e.target.value) openProject(e.target.value);
  });
  document.getElementById("btnNewProject")?.addEventListener("click", () => {
    document.getElementById("newProjectModal").classList.add("open");
    document.getElementById("newProjName").focus();
  });
  document.getElementById("btnConfirmNewProject")?.addEventListener("click", async () => {
    const name = document.getElementById("newProjName").value.trim() || "Untitled Cut";
    const aspect_ratio = document.getElementById("newProjAspect").value;
    const raw_script = document.getElementById("newProjScript").value;
    try {
      const res = await api.createProject({ name, aspect_ratio, raw_script });
      document.getElementById("newProjectModal").classList.remove("open");
      await refreshProjectsList();
      setProject(res.project);
      showToast(`Created "${name}"`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Demo & Uploads
  document.getElementById("btnLoadDemo")?.addEventListener("click", loadTradesDemo);
  document.getElementById("btnEmptyDemo")?.addEventListener("click", loadTradesDemo);
  document.getElementById("btnEmptyUpload")?.addEventListener("click", () => {
    state.leftTab = "media";
    notify("tabs");
    document.getElementById("hiddenFileInput").click();
  });
  document.getElementById("hiddenFileInput")?.addEventListener("change", (e) => {
    if (e.target.files?.length) handleFileUploads(e.target.files);
    e.target.value = "";
  });

  // Aspect Ratio & Pacing
  document.querySelectorAll("#aspectSegmented button").forEach((btn) =>
    btn.addEventListener("click", async () => {
      if (!state.project) return;
      try {
        const res = await api.updateProjectSettings(state.project.id, { aspect_ratio: btn.dataset.aspect });
        setProject(res.project);
      } catch (err) {
        showToast(err.message, true);
      }
    })
  );
  document.querySelectorAll("#pacingSegmented button").forEach((btn) =>
    btn.addEventListener("click", async () => {
      if (!state.project) return;
      try {
        const res = await api.updateProjectSettings(state.project.id, { pacing: btn.dataset.pacing });
        setProject(res.project);
        showToast(`Pacing → ${btn.dataset.pacing}`);
      } catch (err) {
        showToast(err.message, true);
      }
    })
  );

  // Auto-Assemble
  document.getElementById("btnAutoAssemble")?.addEventListener("click", async () => {
    if (!state.project) return showToast("Create or open a project first", true);
    const btn = document.getElementById("btnAutoAssemble");
    btn.disabled = true;
    showToast("Syncing rigs, matching takes & assembling timeline…");
    try {
      const res = await api.assembleProject(state.project.id);
      setProject(res.project);
      player.syncStage(true);
      showToast("Auto-Assemble complete!");
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Transport
  document.getElementById("btnPlayPause")?.addEventListener("click", () => player.toggle());
  document.getElementById("btnStepBack")?.addEventListener("click", () => player.jumpCut(-1));
  document.getElementById("btnStepFwd")?.addEventListener("click", () => player.jumpCut(1));

  document.getElementById("btnProxyMode")?.addEventListener("click", (e) => {
    state.proxyMode = !state.proxyMode;
    e.currentTarget.textContent = state.proxyMode ? "Proxy" : "Orig";
    e.currentTarget.classList.toggle("btn--primary", state.proxyMode);
    e.currentTarget.classList.toggle("btn--subtle", !state.proxyMode);
    player.reloadMediaSources();
    showToast(state.proxyMode ? "Switched preview to fast short-GOP Proxy" : "Switched preview to full-res Original");
  });
  document.getElementById("btnSafeZone")?.addEventListener("click", (e) => {
    state.safeZone = !state.safeZone;
    document.getElementById("safeZoneOverlay").classList.toggle("visible", state.safeZone);
    e.currentTarget.classList.toggle("btn--primary", state.safeZone);
  });
  document.getElementById("btnBypassLook")?.addEventListener("click", (e) => {
    state.bypassLook = !state.bypassLook;
    e.currentTarget.classList.toggle("btn--primary", state.bypassLook);
    player.syncStage(false);
  });

  // Timeline Tools
  document.getElementById("btnSplitClip")?.addEventListener("click", async () => {
    if (!state.project) return;
    const t = state.playhead;
    const target = (state.project.timeline.clips || []).find(
      (c) => c.track === "V1" && t > c.timeline_start + 0.3 && t < c.timeline_end - 0.3
    );
    if (!target) return showToast("Move playhead inside a V1 clip to split", true);
    try {
      const res = await api.splitClip(state.project.id, target.id, t);
      setProject(res.project);
      showToast(`Split clip at ${t.toFixed(1)}s`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("btnDeleteClip")?.addEventListener("click", async () => {
    if (!state.project || !state.selectedClipId) return showToast("Select a clip on the timeline first", true);
    try {
      const res = await api.deleteClip(state.project.id, state.selectedClipId);
      state.selectedClipId = null;
      setProject(res.project);
      showToast("Deleted clip & closed gap");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("btnMarkIn")?.addEventListener("click", () => {
    state.inSec = state.playhead;
    if (state.outSec != null && state.outSec <= state.inSec) state.outSec = null;
    notify("selection");
    updatePlayheadVisual();
  });
  document.getElementById("btnMarkOut")?.addEventListener("click", () => {
    state.outSec = state.playhead;
    if (state.inSec == null || state.inSec >= state.outSec) state.inSec = Math.max(0, state.outSec - 2);
    notify("selection");
    updatePlayheadVisual();
  });
  document.getElementById("btnClearRange")?.addEventListener("click", () => {
    state.inSec = null;
    state.outSec = null;
    notify("selection");
    updatePlayheadVisual();
  });

  // Top bar utilities & modals
  document.getElementById("btnUndo")?.addEventListener("click", undoRevision);
  document.getElementById("btnRedo")?.addEventListener("click", redoRevision);
  document.getElementById("btnHistory")?.addEventListener("click", openHistoryModal);
  document.getElementById("btnSettings")?.addEventListener("click", openSettingsModal);
  document.getElementById("btnSaveSettings")?.addEventListener("click", saveSettingsFromModal);
  document.getElementById("btnExport")?.addEventListener("click", openExportModal);
  document.getElementById("btnLogout")?.addEventListener("click", async () => {
    try { await api.logout(); } catch (_) {}
    window.location.href = "/login";
  });
  document.getElementById("btnStartExport")?.addEventListener("click", triggerExportRender);
  document.getElementById("btnImportSelectedFs")?.addEventListener("click", importSelectedFsFiles);
  document.getElementById("btnShortcuts")?.addEventListener("click", () =>
    document.getElementById("shortcutsModal").classList.add("open")
  );

  document.getElementById("btnTheme")?.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("cutroom-theme", next);
  });

  // Close modals via X button or backdrop click
  document.querySelectorAll("[data-close-modal]").forEach((btn) =>
    btn.addEventListener("click", () => document.getElementById(btn.dataset.closeModal).classList.remove("open"))
  );
  document.querySelectorAll(".modal-backdrop").forEach((bd) =>
    bd.addEventListener("click", (e) => {
      if (e.target === bd) bd.classList.remove("open");
    })
  );

  // Global Studio Keyboard Shortcuts
  document.addEventListener("keydown", (e) => {
    const tag = (e.target?.tagName || "").toLowerCase();
    const isTyping = tag === "input" || tag === "textarea" || tag === "select";

    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
      if (isTyping) return;
      e.preventDefault();
      if (e.shiftKey) redoRevision();
      else undoRevision();
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "e") {
      e.preventDefault();
      openExportModal();
      return;
    }
    if (isTyping) return;

    if (e.code === "Space") {
      e.preventDefault();
      player.toggle();
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      player.jumpCut(-1);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      player.jumpCut(1);
    } else if (e.key.toLowerCase() === "k") {
      player.pause();
    } else if (e.key.toLowerCase() === "l") {
      state.playbackRate = state.isPlaying ? Math.min(2, state.playbackRate + 0.5) : 1;
      if (!state.isPlaying) player.play();
    } else if (e.key.toLowerCase() === "j") {
      player.seek(Math.max(0, state.playhead - 2));
    } else if (e.key.toLowerCase() === "i") {
      document.getElementById("btnMarkIn").click();
    } else if (e.key.toLowerCase() === "o") {
      document.getElementById("btnMarkOut").click();
    } else if (e.key.toLowerCase() === "s") {
      document.getElementById("btnSplitClip").click();
    } else if (e.key === "Delete" || e.key === "Backspace") {
      if (state.selectedClipId) document.getElementById("btnDeleteClip").click();
    } else if (e.key === "?") {
      document.getElementById("shortcutsModal").classList.add("open");
    } else if (e.key === "Escape") {
      document.querySelectorAll(".modal-backdrop.open").forEach((m) => m.classList.remove("open"));
    }
  });
}

async function bootstrap() {
  const savedTheme = localStorage.getItem("cutroom-theme");
  if (savedTheme === "light" || savedTheme === "dark") {
    document.documentElement.dataset.theme = savedTheme;
  }

  initSplitters();
  initTimelineInteractions();
  bindEvents();

  try {
    state.system = await api.getSystem();
    await refreshProjectsList();
    if (state.projectsList.length > 0) {
      await openProject(state.projectsList[0].id);
    } else {
      // Auto-load the real playable TRADES demo on first launch so the studio is immediately alive!
      await loadTradesDemo();
    }
  } catch (err) {
    showToast(`Startup error: ${err.message}`, true);
  }
}

bootstrap();
