/* Interactive Multi-Track NLE Timeline Renderer & Scrub / Trim Controller */
import { api } from "./api.js";
import { player } from "./player.js";
import {
  assetById,
  escapeHtml,
  formatSec,
  notify,
  setProject,
  showToast,
  speakerColor,
  state,
} from "./state.js";

const rulerEl = document.getElementById("timelineRuler");
const canvasEl = document.getElementById("timelineCanvas");
const scrollEl = document.getElementById("timelineScroll");
const playheadEl = document.getElementById("timelinePlayhead");
const rangeBarEl = document.getElementById("timelineRangeBar");
const laneV3 = document.getElementById("laneV3");
const laneV2 = document.getElementById("laneV2");
const laneV1 = document.getElementById("laneV1");
const laneA1 = document.getElementById("laneA1");
const laneA2 = document.getElementById("laneA2");

function pxPerSec() {
  return Number(state.zoomPxPerSec) || 58;
}

function buildWaveBars(waveform, startRatio, endRatio, count = 42) {
  if (!waveform || !waveform.length) {
    return Array.from({ length: Math.min(count, 24) }, () => `<div class="tl-wave-bar" style="height:24%"></div>`).join("");
  }
  const i0 = Math.max(0, Math.floor(startRatio * waveform.length));
  const i1 = Math.min(waveform.length, Math.max(i0 + 1, Math.ceil(endRatio * waveform.length)));
  const slice = waveform.slice(i0, i1);
  const bars = [];
  for (let i = 0; i < count; i++) {
    const idx = Math.min(slice.length - 1, Math.floor((i / count) * slice.length));
    const amp = slice[idx] || 0.08;
    const h = Math.max(10, Math.min(96, Math.round(amp * 94)));
    bars.push(`<div class="tl-wave-bar" style="height:${h}%"></div>`);
  }
  return bars.join("");
}

export function updatePlayheadVisual() {
  const x = Math.max(0, state.playhead * pxPerSec());
  playheadEl.style.transform = `translate3d(${x.toFixed(1)}px, 0, 0)`;

  if (state.inSec != null && state.outSec != null && state.outSec > state.inSec) {
    rangeBarEl.style.display = "block";
    rangeBarEl.style.left = `${state.inSec * pxPerSec()}px`;
    rangeBarEl.style.width = `${(state.outSec - state.inSec) * pxPerSec()}px`;
  } else {
    rangeBarEl.style.display = "none";
  }

  const clearBtn = document.getElementById("btnClearRange");
  if (clearBtn) {
    clearBtn.style.display = state.inSec != null || state.outSec != null ? "inline-flex" : "none";
  }
}

export function renderTimeline() {
  const proj = state.project;
  const dur = Math.max(proj?.timeline?.duration || 0, 12);
  const scale = pxPerSec();
  const totalW = Math.max(scrollEl.clientWidth || 700, Math.ceil((dur + 2) * scale));
  canvasEl.style.width = `${totalW}px`;

  // 1. Timecode Ruler
  const step = scale >= 85 ? 1 : scale >= 45 ? 2 : 5;
  let rulerHtml = "";
  for (let s = 0; s <= Math.ceil(dur + 1); s += step) {
    rulerHtml += `<div class="ruler-tick" style="left:${s * scale}px">${formatSec(s)}</div>`;
  }
  rulerEl.innerHTML = rulerHtml;

  const clips = proj?.timeline?.clips || [];
  const caps = proj?.timeline?.captions || [];

  // 2. V3 Captions & Title Cards (title cards sit in top strip; spoken captions sit cleanly below)
  const hasTitles = caps.some((c) => c.is_title_card);
  laneV3.innerHTML = caps
    .map((cap) => {
      const left = cap.start * scale;
      const width = Math.max(10, (cap.end - cap.start) * scale - 2);
      if (cap.is_title_card) {
        return `<div class="tl-clip tl-clip--caption title-card" style="left:${left}px;width:${width}px;top:2px;bottom:auto;height:12px;font-size:8.5px;line-height:11px;" data-seek="${cap.start}" title="Title Card: ${escapeHtml(cap.text)}">${escapeHtml(cap.text)}</div>`;
      }
      const posStyle = hasTitles ? "top:15px;bottom:2px;height:14px;font-size:9px;line-height:13px;" : "";
      return `<div class="tl-clip tl-clip--caption" style="left:${left}px;width:${width}px;${posStyle}" data-seek="${cap.start}" title="${escapeHtml(cap.text)}">${escapeHtml(cap.text)}</div>`;
    })
    .join("");

  // 3. V2 B-Roll Overlays
  laneV2.innerHTML = clips
    .filter((c) => c.track === "V2")
    .map((clip) => {
      const left = clip.timeline_start * scale;
      const width = Math.max(28, (clip.timeline_end - clip.timeline_start) * scale - 2);
      const sel = clip.id === state.selectedClipId ? " selected" : "";
      return `<div class="tl-clip tl-clip--v2${sel}" style="left:${left}px;width:${width}px;" data-clip-id="${clip.id}" title="${escapeHtml(clip.label)}">${escapeHtml(clip.label)}</div>`;
    })
    .join("");

  // 4. V1 Main Video Track
  const v1Clips = clips.filter((c) => c.track === "V1").sort((a, b) => a.timeline_start - b.timeline_start);
  laneV1.innerHTML = v1Clips
    .map((clip) => {
      const asset = assetById(clip.asset_id);
      const left = clip.timeline_start * scale;
      const width = Math.max(36, (clip.timeline_end - clip.timeline_start) * scale - 2);
      const sel = clip.id === state.selectedClipId ? " selected" : "";
      const bgStyle = asset?.filmstrip_url ? `background-image:url('${asset.filmstrip_url}');` : "";
      const color = speakerColor(clip.speaker);
      const durTxt = `${(clip.timeline_end - clip.timeline_start).toFixed(1)}s`;
      const badges = [];
      if (clip.layout && clip.layout !== "single") badges.push(clip.layout.toUpperCase());
      if (clip.zoom > 1.02) badges.push(`${Math.round(clip.zoom * 100)}%`);
      if (clip.camera_options?.length > 1) badges.push(`${clip.camera_options.length} CAM`);

      return `
        <div class="tl-clip tl-clip--v1${sel}" style="left:${left}px;width:${width}px;${bgStyle}" data-clip-id="${clip.id}">
          <div class="tl-clip-stripe" style="background:${color};"></div>
          <div class="tl-clip-scrim"></div>
          <div class="tl-trim-handle tl-trim-handle--left" data-trim="left" data-clip-id="${clip.id}" title="Drag to trim start"></div>
          <div class="tl-clip-content">
            <div class="tl-clip-title">${escapeHtml(clip.label || asset?.filename || "Clip")}</div>
            <div class="tl-clip-sub">
              <span>${durTxt}</span>
              ${badges.map((b) => `<span>· ${escapeHtml(b)}</span>`).join("")}
            </div>
          </div>
          <div class="tl-trim-handle tl-trim-handle--right" data-trim="right" data-clip-id="${clip.id}" title="Drag to trim end"></div>
        </div>
      `;
    })
    .join("");

  // 5. A1 Dialogue / Synced Mic Waveforms (mirrors V1 audio sources + shows J/L cuts)
  laneA1.innerHTML = v1Clips
    .map((clip) => {
      const audioAsset = assetById(clip.audio_asset_id || clip.asset_id);
      const jLead = Math.min(clip.timeline_start, Number(clip.j_cut_sec) || 0);
      const left = Math.max(0, (clip.timeline_start - jLead) * scale);
      const width = Math.max(28, (clip.timeline_end - clip.timeline_start + jLead) * scale - 2);
      const totalD = Math.max(audioAsset?.duration || 1, 0.1);
      const r0 = Math.max(0, (clip.source_start + (clip.audio_offset_sec || 0)) / totalD);
      const r1 = Math.min(1, (clip.source_end + (clip.audio_offset_sec || 0)) / totalD);
      const barCount = Math.max(14, Math.min(68, Math.floor(width / 4.5)));
      const micName = clip.audio_asset_id && audioAsset ? `${audioAsset.role} (Synced)` : "Cam Audio";
      const sel = clip.id === state.selectedClipId ? " selected" : "";

      return `
        <div class="tl-clip tl-clip--audio${sel}" style="left:${left}px;width:${width}px;" data-clip-id="${clip.id}">
          <div class="tl-wave-bars">${buildWaveBars(audioAsset?.waveform, r0, r1, barCount)}</div>
          <div class="tl-clip-content" style="padding:3px 6px;">
            <div class="tl-clip-sub" style="color:var(--text-primary);font-weight:600;">${escapeHtml(micName)} ${clip.gain_db ? `(${clip.gain_db > 0 ? "+" : ""}${clip.gain_db}dB)` : ""}</div>
          </div>
        </div>
      `;
    })
    .join("");

  // 6. A2 Music Bed with visual ducking indicator
  laneA2.innerHTML = clips
    .filter((c) => c.track === "A2")
    .map((clip) => {
      const asset = assetById(clip.asset_id);
      const left = clip.timeline_start * scale;
      const width = Math.max(48, (clip.timeline_end - clip.timeline_start) * scale - 2);
      const barCount = Math.max(24, Math.min(120, Math.floor(width / 6)));
      const sel = clip.id === state.selectedClipId ? " selected" : "";
      const volTxt = clip.gain_db <= -55 ? "MUTED" : `${clip.gain_db.toFixed(0)} dB · Auto-Ducked`;
      return `
        <div class="tl-clip tl-clip--music${sel}" style="left:${left}px;width:${width}px;" data-clip-id="${clip.id}">
          <div class="tl-wave-bars">${buildWaveBars(asset?.waveform, 0, 1, barCount)}</div>
          <div class="tl-clip-content" style="padding:3px 7px;justify-content:center;">
            <div class="tl-clip-sub" style="color:var(--text-primary);font-weight:600;">${escapeHtml(clip.label)} · ${volTxt}</div>
          </div>
        </div>
      `;
    })
    .join("");

  updatePlayheadVisual();
}

export function initTimelineInteractions() {
  // Scrub playhead by clicking or dragging on the timecode ruler
  let scrubbing = false;
  const timeFromEvent = (e) => {
    const rect = canvasEl.getBoundingClientRect();
    const x = Math.max(0, e.clientX - rect.left);
    return x / pxPerSec();
  };

  rulerEl.addEventListener("pointerdown", (e) => {
    scrubbing = true;
    rulerEl.setPointerCapture(e.pointerId);
    player.seek(timeFromEvent(e));
  });
  rulerEl.addEventListener("pointermove", (e) => {
    if (!scrubbing) return;
    player.seek(timeFromEvent(e));
  });
  rulerEl.addEventListener("pointerup", () => {
    scrubbing = false;
  });

  // Click clips to select & jump playhead, or drag trim handles on V1
  let trimDrag = null;

  canvasEl.addEventListener("pointerdown", (e) => {
    const handle = e.target.closest(".tl-trim-handle");
    if (handle) {
      e.stopPropagation();
      const cid = handle.dataset.clipId;
      const clip = (state.project?.timeline?.clips || []).find((c) => c.id === cid);
      if (!clip) return;
      trimDrag = {
        clipId: cid,
        side: handle.dataset.trim,
        startX: e.clientX,
        origStart: clip.source_start,
        origEnd: clip.source_end,
      };
      canvasEl.setPointerCapture(e.pointerId);
      return;
    }

    const capEl = e.target.closest("[data-seek]");
    if (capEl) {
      player.seek(Number(capEl.dataset.seek));
      return;
    }

    const clipEl = e.target.closest("[data-clip-id]");
    if (clipEl) {
      const cid = clipEl.dataset.clipId;
      const clip = (state.project?.timeline?.clips || []).find((c) => c.id === cid);
      state.selectedClipId = cid;
      if (clip?.beat_id) state.selectedBeatId = clip.beat_id;
      if (clip && (state.playhead < clip.timeline_start || state.playhead > clip.timeline_end)) {
        player.seek(clip.timeline_start);
      }
      notify("selection");
    }
  });

  canvasEl.addEventListener("pointerup", async (e) => {
    if (!trimDrag || !state.project) return;
    const dx = e.clientX - trimDrag.startX;
    const dt = dx / pxPerSec();
    const { clipId, side, origStart, origEnd } = trimDrag;
    trimDrag = null;
    if (Math.abs(dt) < 0.08) return;

    const clip = (state.project.timeline.clips || []).find((c) => c.id === clipId);
    const asset = clip ? assetById(clip.asset_id) : null;
    const maxDur = asset?.duration || origEnd + 10;
    const body = {};
    if (side === "left") {
      body.source_start = Math.max(0, Math.min(origEnd - 0.35, Number((origStart + dt).toFixed(3))));
    } else {
      body.source_end = Math.min(maxDur, Math.max(origStart + 0.35, Number((origEnd + dt).toFixed(3))));
    }
    try {
      const res = await api.updateClip(state.project.id, clipId, body);
      setProject(res.project);
      player.syncStage(true);
      showToast("Trimmed clip & reflowed timeline");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Zoom slider
  const zoomInput = document.getElementById("timelineZoom");
  zoomInput?.addEventListener("input", () => {
    state.zoomPxPerSec = Number(zoomInput.value);
    renderTimeline();
  });
}
