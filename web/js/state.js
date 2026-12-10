/* Reactive central state store for Cutroom Studio */

export const state = {
  system: null,
  appSettings: {},
  projectsList: [],
  project: null,

  // UI Navigation
  leftTab: "script",        // script | media | sync
  scriptMode: "beats",      // beats | raw
  rightTab: "director",     // director | inspector
  expandedBeats: new Set(),

  // Selection & Director Scope
  selectedClipId: null,
  selectedBeatId: null,
  inSec: null,
  outSec: null,

  // Playback & Timeline
  playhead: 0,
  isPlaying: false,
  playbackRate: 1,
  zoomPxPerSec: 58,
  proxyMode: true,
  safeZone: false,
  bypassLook: false,

  // AI Director
  selectedProvider: "auto",
  directorBusy: false,

  // Active export
  activeExport: null,
};

const listeners = new Set();

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function notify(reason = "all") {
  for (const fn of listeners) {
    try { fn(reason); } catch (err) { console.error("Listener error:", err); }
  }
}

export function setProject(project, reason = "project") {
  state.project = project;
  if (project) {
    // Keep selected clip valid
    const clips = project.timeline?.clips || [];
    if (state.selectedClipId && !clips.some((c) => c.id === state.selectedClipId)) {
      state.selectedClipId = null;
    }
    const beats = project.beats || [];
    if (state.selectedBeatId && !beats.some((b) => b.id === state.selectedBeatId)) {
      state.selectedBeatId = null;
    }
    const dur = project.timeline?.duration || 0;
    if (state.playhead > dur) state.playhead = 0;
  }
  notify(reason);
}

export function assetById(assetId) {
  return (state.project?.assets || []).find((a) => a.id === assetId) || null;
}

export function clipById(clipId) {
  return (state.project?.timeline?.clips || []).find((c) => c.id === clipId) || null;
}

export function beatById(beatId) {
  return (state.project?.beats || []).find((b) => b.id === beatId) || null;
}

export function getV1Clips() {
  return (state.project?.timeline?.clips || [])
    .filter((c) => c.track === "V1")
    .sort((a, b) => a.timeline_start - b.timeline_start);
}

export function speakerColor(speaker) {
  const sp = (speaker || "").trim().toLowerCase();
  if (!sp || sp === "b-roll") return "var(--broll)";
  if (sp === "music") return "var(--speaker-c)";
  if (sp === "both" || sp === "together") return "var(--speaker-c)";
  const unique = [];
  for (const b of state.project?.beats || []) {
    const n = (b.speaker || "").trim().toLowerCase();
    if (n && !["both", "together", "b-roll", "music"].includes(n) && !unique.includes(n)) {
      unique.push(n);
    }
  }
  const idx = unique.indexOf(sp);
  if (idx === 0) return "var(--speaker-a)";
  if (idx === 1) return "var(--speaker-b)";
  if (idx === 2) return "var(--speaker-c)";
  return "var(--speaker-a)";
}

export function formatTimecode(sec, fps = 30) {
  const s = Math.max(0, Number(sec) || 0);
  const totalFrames = Math.floor(s * fps);
  const f = totalFrames % fps;
  const ss = Math.floor(s) % 60;
  const mm = Math.floor(s / 60) % 60;
  const hh = Math.floor(s / 3600);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(hh)}:${pad(mm)}:${pad(ss)}:${pad(f)}`;
}

export function formatSec(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const m = Math.floor(s / 60);
  const rem = (s % 60).toFixed(1).padStart(4, "0");
  return `${m}:${rem}`;
}

export function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let val = bytes;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i += 1;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function showToast(message, isError = false) {
  const rack = document.getElementById("toastRack");
  if (!rack) return;
  const el = document.createElement("div");
  el.className = `toast${isError ? " toast--error" : ""}`;
  el.textContent = message;
  rack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(6px)";
    el.style.transition = "all 180ms ease";
    setTimeout(() => el.remove(), 200);
  }, isError ? 4400 : 2800);
}
