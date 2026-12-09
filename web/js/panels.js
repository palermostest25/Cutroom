/* Left Dock (Script/Takes, Media Bin, Sync Groups), Right Dock (AI Director, Inspector), and Studio Modals */
import { api } from "./api.js";
import { player } from "./player.js";
import {
  assetById,
  beatById,
  clipById,
  escapeHtml,
  formatBytes,
  formatSec,
  notify,
  setProject,
  showToast,
  speakerColor,
  state,
} from "./state.js";

// ── Left Dock Renderer ─────────────────────────────────────────────────────

export function renderLeftDock() {
  const container = document.getElementById("leftDockBody");
  const proj = state.project;

  document.getElementById("mediaCountBadge").textContent = String(proj?.assets?.length || 0);
  document.getElementById("syncCountBadge").textContent = String(proj?.sync_groups?.length || 0);

  if (!proj) {
    container.innerHTML = `<div class="empty-note">Create a project or load the <strong>TRADES Demo</strong> to start editing.</div>`;
    return;
  }

  if (state.leftTab === "script") renderScriptTab(container, proj);
  else if (state.leftTab === "media") renderMediaTab(container, proj);
  else renderSyncTab(container, proj);
}

function renderScriptTab(container, proj) {
  const mode = state.scriptMode;
  const beats = proj.beats || [];

  let html = `
    <div class="section-toolbar">
      <div class="segmented">
        <button data-script-mode="beats" class="${mode === "beats" ? "active" : ""}">Beats (${beats.length})</button>
        <button data-script-mode="raw" class="${mode === "raw" ? "active" : ""}">Edit Script</button>
      </div>
      ${mode === "raw" ? `<button class="btn btn--primary btn--sm" id="btnSaveScript">Parse &amp; Match</button>` : ""}
    </div>
  `;

  if (mode === "raw" || beats.length === 0) {
    html += `
      <textarea class="script-editor-area" id="rawScriptInput" placeholder="Paste any AI script or dialogue here...&#10;&#10;## HOOK&#10;[TEXT: HEY, WE'RE TRADES]&#10;DENBY: Yo! We're TRADES...&#10;CONNOR: And we shoot from two houses...">${escapeHtml(proj.raw_script || "")}</textarea>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:8px;">
        <span style="font-size:11px;color:var(--text-muted);">Supports speakers, ## scenes, [B-ROLL: ...], [TEXT: ...]</span>
        <button class="btn btn--primary btn--sm" id="btnSaveScriptBottom">Save &amp; Match Takes</button>
      </div>
    `;
    container.innerHTML = html;
    const doSave = async () => {
      const txt = document.getElementById("rawScriptInput").value;
      try {
        const res = await api.updateScript(proj.id, txt, true);
        state.scriptMode = "beats";
        setProject(res.project);
        showToast(`Parsed ${res.project.beats.length} script beats`);
      } catch (err) {
        showToast(err.message, true);
      }
    };
    document.getElementById("btnSaveScript")?.addEventListener("click", doSave);
    document.getElementById("btnSaveScriptBottom")?.addEventListener("click", doSave);
  } else {
    html += `<div class="beat-list">`;
    for (const beat of beats) {
      const sel = beat.id === state.selectedBeatId ? " selected" : "";
      const excl = beat.included === false ? " excluded" : "";
      const selectedTake = (beat.takes || []).find((t) => t.id === beat.selected_take_id) || beat.takes?.[0];
      const expanded = state.expandedBeats.has(beat.id);
      const color = speakerColor(beat.speaker);

      html += `
        <div class="beat-card${sel}${excl}" data-beat-card="${beat.id}">
          <div class="beat-top">
            <span class="speaker-tag">
              <span class="speaker-dot" style="background:${color};"></span>
              ${escapeHtml(beat.speaker || "Speaker")}
              <span class="beat-num">#${beat.index} · ${escapeHtml(beat.scene)}</span>
            </span>
            <button class="btn btn--subtle btn--sm" data-toggle-beat="${beat.id}" title="${beat.included ? "Skip beat in cut" : "Include beat in cut"}">
              ${beat.included ? "On" : "Off"}
            </button>
          </div>
          <p class="beat-text">${escapeHtml(beat.text)}</p>
          ${
            beat.broll_cue || beat.on_screen_text || beat.direction
              ? `<div class="beat-cues">
                  ${beat.on_screen_text ? `<span class="cue-pill cue-pill--title">TEXT: ${escapeHtml(beat.on_screen_text)}</span>` : ""}
                  ${beat.broll_cue ? `<span class="cue-pill cue-pill--broll">B-ROLL: ${escapeHtml(beat.broll_cue)}</span>` : ""}
                  ${beat.direction ? `<span class="cue-pill">${escapeHtml(beat.direction)}</span>` : ""}
                </div>`
              : ""
          }
          <div class="beat-take-bar">
            ${
              selectedTake
                ? `<button class="take-summary-btn" data-expand-takes="${beat.id}">
                    <span>${escapeHtml(selectedTake.label)}</span>
                    <span class="score-badge">${Math.round(selectedTake.score)}%</span>
                    <span>(${beat.takes.length} ${beat.takes.length === 1 ? "take" : "takes"}) ${expanded ? "▴" : "▾"}</span>
                  </button>`
                : `<span style="font-size:11px;color:var(--text-muted);">No matched footage yet</span>`
            }
            <button class="btn btn--subtle btn--sm" data-fix-beat="${beat.id}" title="Send this beat straight to AI Director">Fix</button>
          </div>
          ${
            expanded && beat.takes?.length
              ? `<div class="takes-drawer">
                  ${beat.takes
                    .map((tk) => {
                      const active = tk.id === beat.selected_take_id ? " active" : "";
                      const b = tk.score_breakdown || {};
                      return `
                        <button class="take-option${active}" data-select-take="${tk.id}" data-beat-id="${beat.id}">
                          <div class="take-option-head">
                            <span>${escapeHtml(tk.label)}</span>
                            <span class="score-badge">${Math.round(tk.score)}%</span>
                          </div>
                          <div class="take-option-transcript">"${escapeHtml(tk.transcript || beat.text)}"</div>
                          <div class="take-axes">
                            <span>Script ${b.script ?? "—"}</span>
                            <span>Audio ${b.audio ?? "—"}</span>
                            <span>Pace ${b.pacing ?? "—"}</span>
                            <span>Sharp ${b.visual ?? "—"}</span>
                          </div>
                        </button>
                      `;
                    })
                    .join("")}
                </div>`
              : ""
          }
        </div>
      `;
    }
    html += `</div>`;
    container.innerHTML = html;

    // Bind Beat Card events
    container.querySelectorAll("[data-beat-card]").forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        const bid = card.dataset.beatCard;
        state.selectedBeatId = bid;
        const v1Clip = (proj.timeline.clips || []).find((c) => c.track === "V1" && c.beat_id === bid);
        if (v1Clip) {
          state.selectedClipId = v1Clip.id;
          player.seek(v1Clip.timeline_start);
        }
        notify("selection");
      });
    });

    container.querySelectorAll("[data-expand-takes]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const bid = btn.dataset.expandTakes;
        if (state.expandedBeats.has(bid)) state.expandedBeats.delete(bid);
        else state.expandedBeats.add(bid);
        renderLeftDock();
      });
    });

    container.querySelectorAll("[data-select-take]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        try {
          const res = await api.updateBeat(proj.id, btn.dataset.beatId, {
            selected_take_id: btn.dataset.selectTake,
            reassemble: true,
          });
          setProject(res.project);
          player.syncStage(true);
          showToast("Swapped take & updated timeline");
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    container.querySelectorAll("[data-toggle-beat]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const b = beatById(btn.dataset.toggleBeat);
        if (!b) return;
        try {
          const res = await api.updateBeat(proj.id, b.id, { included: !b.included, reassemble: true });
          setProject(res.project);
          player.syncStage(true);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    container.querySelectorAll("[data-fix-beat]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const bid = btn.dataset.fixBeat;
        state.selectedBeatId = bid;
        const v1Clip = (proj.timeline.clips || []).find((c) => c.track === "V1" && c.beat_id === bid);
        if (v1Clip) {
          state.selectedClipId = v1Clip.id;
          player.seek(v1Clip.timeline_start);
        }
        state.rightTab = "director";
        notify("selection");
        document.getElementById("directorInput")?.focus();
      });
    });
  }

  container.querySelectorAll("[data-script-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.scriptMode = btn.dataset.scriptMode;
      renderLeftDock();
    });
  });
}

function renderMediaTab(container, proj) {
  const assets = proj.assets || [];
  let html = `
    <div class="dropzone" id="mediaDropzone">
      <div class="dropzone-title">Drop cameras, takes, lav mics, B-roll &amp; music</div>
      <div class="dropzone-sub">Multi-house recordings stay separate; same-room cams &amp; mics auto-sync.</div>
      <div class="dropzone-actions">
        <button class="btn btn--primary btn--sm" id="btnUploadFiles">Upload Files</button>
        <button class="btn btn--sm" id="btnBrowseLocal">Browse Local Disk</button>
      </div>
    </div>
    <div class="asset-list">
  `;

  if (!assets.length) {
    html += `<div class="empty-note">No media imported yet. Drop files above or click <strong>TRADES Demo</strong> in the top bar.</div>`;
  } else {
    for (const a of assets) {
      const resTxt = a.has_video ? `${a.width}×${a.height}` : `${a.snr_db}dB SNR`;
      const syncTxt = a.sync_group_id ? ` · Synced` : "";
      html += `
        <div class="asset-card" data-asset-id="${a.id}">
          <div class="asset-card-main">
            <div class="asset-thumb">
              ${
                a.poster_url
                  ? `<img src="${a.poster_url}" alt="" loading="lazy" />`
                  : `<span style="font-family:var(--font-mono);font-size:10px;text-transform:uppercase;">${escapeHtml(a.kind)}</span>`
              }
              <span class="asset-dur">${formatSec(a.duration)}</span>
            </div>
            <div class="asset-info">
              <div class="asset-name" title="${escapeHtml(a.filename)}">${escapeHtml(a.filename)}</div>
              <div class="asset-meta">
                <span>${escapeHtml(a.role)}</span>
                <span>· ${resTxt}</span>
                <span>· ${a.lufs} LUFS${syncTxt}</span>
              </div>
            </div>
          </div>
          <div class="asset-tags-row">
            <select class="mini-select" data-asset-field="kind" data-id="${a.id}" title="Media type">
              ${["video", "audio", "broll", "music"].map((k) => `<option value="${k}" ${a.kind === k ? "selected" : ""}>${k}</option>`).join("")}
            </select>
            <input class="mini-input" data-asset-field="speaker" data-id="${a.id}" value="${escapeHtml(a.speaker)}" placeholder="Speaker" title="Speaker name" />
            <input class="mini-input" data-asset-field="location" data-id="${a.id}" value="${escapeHtml(a.location)}" placeholder="House / Room" title="Recording location" />
            <button class="btn btn--subtle btn--sm btn--danger" data-del-asset="${a.id}" title="Remove asset">✕</button>
          </div>
        </div>
      `;
    }
  }
  html += `</div>`;
  container.innerHTML = html;

  const dz = document.getElementById("mediaDropzone");
  const uploadInput = document.getElementById("hiddenFileInput");
  document.getElementById("btnUploadFiles")?.addEventListener("click", () => uploadInput.click());
  document.getElementById("btnBrowseLocal")?.addEventListener("click", () => openFsBrowser());

  dz?.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz?.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz?.addEventListener("drop", async (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (!e.dataTransfer?.files?.length) return;
    await handleFileUploads(e.dataTransfer.files);
  });

  container.querySelectorAll("[data-asset-field]").forEach((el) => {
    el.addEventListener("change", async () => {
      try {
        const res = await api.updateAsset(proj.id, el.dataset.id, { [el.dataset.assetField]: el.value });
        setProject(res.project);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  container.querySelectorAll("[data-del-asset]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api.deleteAsset(proj.id, btn.dataset.delAsset);
        setProject(res.project);
        showToast("Removed media asset");
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

function renderSyncTab(container, proj) {
  const groups = proj.sync_groups || [];
  let html = `
    <div class="section-toolbar">
      <span style="font-size:11.5px;color:var(--text-secondary);">Auto-clustered camera &amp; mic rigs</span>
      <button class="btn btn--sm" id="btnResyncNow">Re-Sync All</button>
    </div>
  `;

  if (!groups.length) {
    html += `<div class="empty-note">No multi-cam / external-mic sync rigs detected yet. Click <strong>Auto-Assemble</strong> once you add multiple cameras or a separate mic recorded in the same room.</div>`;
  } else {
    for (const grp of groups) {
      html += `
        <div class="sync-card">
          <div class="sync-card-head">
            <span class="sync-card-title">${escapeHtml(grp.name)}</span>
            <span class="cue-pill">${grp.members.length} sources</span>
          </div>
          ${grp.members
            .map((mem) => {
              const a = assetById(mem.asset_id);
              if (!a) return "";
              const ms = Math.round((mem.offset_sec || 0) * 1000);
              return `
                <div class="sync-member">
                  <div class="sync-member-top">
                    <span><strong>${escapeHtml(a.role)}</strong> · ${escapeHtml(a.filename)}</span>
                    <span class="score-badge">${Math.round((mem.confidence || 1) * 100)}%</span>
                  </div>
                  <div class="sync-offset-row">
                    <label style="display:flex;align-items:center;gap:4px;cursor:pointer;">
                      <input type="radio" name="aud_master_${grp.id}" value="${a.id}" ${mem.is_audio_master ? "checked" : ""} data-sync-master="${grp.id}" />
                      <span>Mic Master</span>
                    </label>
                    <input type="range" class="range-slider" min="-2000" max="2000" step="10" value="${ms}" data-sync-nudge="${grp.id}" data-asset-id="${a.id}" ${mem.is_primary_cam ? "disabled" : ""} />
                    <span style="min-width:56px;text-align:right;">${ms >= 0 ? "+" : ""}${ms}ms</span>
                  </div>
                </div>
              `;
            })
            .join("")}
        </div>
      `;
    }
  }
  container.innerHTML = html;

  document.getElementById("btnResyncNow")?.addEventListener("click", async () => {
    try {
      showToast("Running acoustic cross-correlation sync…");
      const res = await api.assembleProject(proj.id);
      setProject(res.project);
      player.syncStage(true);
      showToast(`Synced ${res.project.sync_groups.length} rig(s)`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  container.querySelectorAll("[data-sync-master]").forEach((radio) => {
    radio.addEventListener("change", async () => {
      try {
        const res = await api.updateSyncGroup(proj.id, radio.dataset.syncMaster, { audio_master_id: radio.value });
        setProject(res.project);
        player.syncStage(true);
        showToast("Updated rig Audio Master");
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  container.querySelectorAll("[data-sync-nudge]").forEach((slider) => {
    slider.addEventListener("change", async () => {
      const sec = Number(slider.value) / 1000;
      try {
        const res = await api.updateSyncGroup(proj.id, slider.dataset.syncNudge, {
          member_offsets: { [slider.dataset.assetId]: sec },
        });
        setProject(res.project);
        player.syncStage(true);
        showToast(`Nudged sync offset to ${slider.value}ms`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

// ── Right Dock: AI Director & Inspector ────────────────────────────────────

export function renderRightDock() {
  const container = document.getElementById("rightDockBody");
  const proj = state.project;
  if (!proj) {
    container.innerHTML = `<div class="dock-scroll"><div class="empty-note">Open or create a project to use the AI Director and Clip Inspector.</div></div>`;
    return;
  }
  if (state.rightTab === "director") renderDirectorTab(container, proj);
  else renderInspectorTab(container, proj);
}

function getCurrentDirectorScope() {
  const scope = { playhead_sec: Number(state.playhead.toFixed(3)) };
  let label = "Scope: Whole Edit";
  let isScoped = false;

  if (state.inSec != null && state.outSec != null && state.outSec > state.inSec) {
    scope.in_sec = Number(state.inSec.toFixed(3));
    scope.out_sec = Number(state.outSec.toFixed(3));
    label = `Range: ${formatSec(state.inSec)} – ${formatSec(state.outSec)}`;
    isScoped = true;
  } else if (state.selectedClipId) {
    const clip = clipById(state.selectedClipId);
    if (clip) {
      scope.clip_id = clip.id;
      if (clip.beat_id) scope.beat_id = clip.beat_id;
      label = `Selected: ${clip.label}`;
      isScoped = true;
    }
  } else if (state.selectedBeatId) {
    const beat = beatById(state.selectedBeatId);
    if (beat) {
      scope.beat_id = beat.id;
      label = `Selected: Beat #${beat.index} (${beat.speaker})`;
      isScoped = true;
    }
  }
  return { scope, label, isScoped };
}

function renderDirectorTab(container, proj) {
  const providers = state.system?.providers || [];
  const { label: scopeLabel, isScoped } = getCurrentDirectorScope();
  const msgs = proj.director_chat || [];

  const providerOptions = [
    `<option value="auto" ${state.selectedProvider === "auto" ? "selected" : ""}>Auto (Best Available)</option>`,
    ...providers.map(
      (p) =>
        `<option value="${p.id}" ${state.selectedProvider === p.id ? "selected" : ""}>${escapeHtml(p.name)}${p.available ? "" : " (Setup)"}</option>`
    ),
  ].join("");

  const quickPrompts = [
    "Swap to the alternate take",
    "Cut to the wide camera",
    "Punch in 15% on this bit",
    "Make this split screen",
    "Tighter snappy pacing",
    "Kodak Warm look",
    "Lower the music bed",
  ];

  container.innerHTML = `
    <div class="director-wrap">
      <div class="director-top-controls">
        <div class="provider-row">
          <select id="directorProviderSelect" aria-label="AI Director Provider">${providerOptions}</select>
          <button class="btn btn--sm" id="btnOpenProviderSettings" title="Configure Antigravity, Claude, Gemini, Ollama">Configure</button>
        </div>
        <div class="scope-banner${isScoped ? "" : " scope-banner--all"}">
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(scopeLabel)}</span>
          ${isScoped ? `<button class="btn btn--subtle btn--sm" id="btnClearDirectorScope" title="Target whole edit">All</button>` : ""}
        </div>
      </div>

      <div class="director-thread" id="directorThread">
        ${
          msgs.length === 0
            ? `<div class="empty-note">
                Click any beat, clip, or mark an <strong>I / O</strong> range — then tell the Director what you don't like.<br /><br />
                Works with <strong>Antigravity</strong>, Claude Code, Codex, Gemini, OpenRouter, Ollama, or offline.
              </div>`
            : msgs
                .map((m) => {
                  const opsHtml = (m.operations || []).length
                    ? `<div class="diff-chips">${m.operations
                        .map((o) => `<span class="diff-chip">${escapeHtml(o.detail || o.op)}</span>`)
                        .join("")}</div>`
                    : "";
                  return `
                    <div class="chat-msg chat-msg--${m.role}">
                      <div class="chat-msg-meta">
                        <span>${m.role === "user" ? "You" : `Director · ${escapeHtml(m.provider || "local")}`}</span>
                        ${m.revision_id ? `<button class="btn btn--subtle btn--sm" data-undo-rev="1" style="height:18px;font-size:10px;">Undo</button>` : ""}
                      </div>
                      <div>${escapeHtml(m.content)}</div>
                      ${opsHtml}
                    </div>
                  `;
                })
                .join("")
        }
      </div>

      <div class="quick-chips">
        ${quickPrompts.map((q) => `<button class="quick-chip" data-quick-prompt="${escapeHtml(q)}">${escapeHtml(q)}</button>`).join("")}
      </div>

      <div class="director-composer">
        <textarea id="directorInput" rows="2" placeholder="Hey, swap this bit to take 2 and punch in 15%…"></textarea>
        <button class="btn btn--primary" id="btnSendDirector" ${state.directorBusy ? "disabled" : ""}>${state.directorBusy ? "…" : "Apply"}</button>
      </div>
    </div>
  `;

  const thread = document.getElementById("directorThread");
  if (thread) thread.scrollTop = thread.scrollHeight;

  document.getElementById("directorProviderSelect")?.addEventListener("change", (e) => {
    state.selectedProvider = e.target.value;
  });
  document.getElementById("btnOpenProviderSettings")?.addEventListener("click", () => openSettingsModal());
  document.getElementById("btnClearDirectorScope")?.addEventListener("click", () => {
    state.selectedClipId = null;
    state.selectedBeatId = null;
    state.inSec = null;
    state.outSec = null;
    notify("selection");
  });

  const submitPrompt = async (customText) => {
    const input = document.getElementById("directorInput");
    const text = (customText ?? input.value).trim();
    if (!text || state.directorBusy) return;
    state.directorBusy = true;
    renderRightDock();
    try {
      const { scope } = getCurrentDirectorScope();
      const res = await api.sendDirectorPrompt(proj.id, text, state.selectedProvider, scope);
      state.directorBusy = false;
      setProject(res.project);
      player.syncStage(true);
      if (res.applied?.length) {
        showToast(`Director applied ${res.applied.length} change(s)`);
      }
    } catch (err) {
      state.directorBusy = false;
      renderRightDock();
      showToast(err.message, true);
    }
  };

  document.getElementById("btnSendDirector")?.addEventListener("click", () => submitPrompt());
  document.getElementById("directorInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitPrompt();
    }
  });
  container.querySelectorAll("[data-quick-prompt]").forEach((chip) => {
    chip.addEventListener("click", () => submitPrompt(chip.dataset.quickPrompt));
  });
  container.querySelectorAll("[data-undo-rev]").forEach((btn) => {
    btn.addEventListener("click", () => window.cutroomUndo?.());
  });
}

function renderInspectorTab(container, proj) {
  const clip = clipById(state.selectedClipId) || (proj.timeline.clips || []).find((c) => c.track === "V1");
  if (!clip) {
    container.innerHTML = `<div class="dock-scroll"><div class="empty-note">Select any clip on the timeline to adjust cameras, framing, look, or audio.</div></div>`;
    return;
  }

  const asset = assetById(clip.asset_id);
  const looks = state.system?.looks || [];
  const videoAssets = (proj.assets || []).filter((a) => a.has_video && a.id !== clip.asset_id);
  const audioAssets = (proj.assets || []).filter((a) => a.has_audio && a.kind !== "music");

  const camHtml =
    clip.camera_options?.length > 1
      ? `<div class="inspector-group">
          <div class="inspector-label"><span>Synced Camera Angle</span><span class="inspector-val">${clip.camera_options.length} cams</span></div>
          <div class="segmented segmented--full">
            ${clip.camera_options
              .map((cid) => {
                const ca = assetById(cid);
                if (!ca) return "";
                return `<button data-ins-cam="${cid}" class="${cid === clip.asset_id ? "active" : ""}">${escapeHtml(ca.role)}</button>`;
              })
              .join("")}
          </div>
        </div>`
      : "";

  container.innerHTML = `
    <div class="dock-scroll">
      <div class="inspector-group">
        <div class="inspector-label"><span>Selected Clip</span><span class="inspector-val">${(clip.timeline_end - clip.timeline_start).toFixed(2)}s</span></div>
        <div style="font-size:13px;font-weight:650;margin-bottom:2px;">${escapeHtml(clip.label || asset?.filename || "Clip")}</div>
        <div style="font-family:var(--font-mono);font-size:10.5px;color:var(--text-muted);">
          ${escapeHtml(asset?.filename || "")} · In ${formatSec(clip.source_start)} → Out ${formatSec(clip.source_end)}
        </div>
      </div>

      ${camHtml}

      <div class="inspector-group">
        <div class="inspector-label"><span>Framing &amp; Multi-Person Layout</span></div>
        <div class="field-row">
          <div class="segmented segmented--full">
            ${["crop", "smart_fit", "bars"]
              .map((m) => `<button data-ins-framing="${m}" class="${clip.framing === m ? "active" : ""}">${m.replace("_", " ")}</button>`)
              .join("")}
          </div>
        </div>
        <div class="field-row">
          <div class="segmented segmented--full">
            ${[
              ["single", "Single"],
              ["split_v", "Split V"],
              ["split_h", "Split H"],
              ["pip", "PiP"],
            ]
              .map(([k, lbl]) => `<button data-ins-layout="${k}" class="${clip.layout === k ? "active" : ""}">${lbl}</button>`)
              .join("")}
          </div>
        </div>
        ${
          clip.layout !== "single"
            ? `<div class="field-row">
                <label class="inspector-label"><span>Second Camera / House</span></label>
                <select class="form-select" id="insSecondaryAsset">
                  <option value="">None</option>
                  ${videoAssets
                    .map(
                      (va) =>
                        `<option value="${va.id}" ${clip.secondary_asset_id === va.id ? "selected" : ""}>${escapeHtml(va.speaker || va.role)} · ${escapeHtml(va.filename)}</option>`
                    )
                    .join("")}
                </select>
              </div>`
            : ""
        }
        <div class="field-row">
          <div class="inspector-label"><span>Punch-in Zoom</span><span class="inspector-val" id="zoomVal">${Math.round((clip.zoom || 1) * 100)}%</span></div>
          <input type="range" class="range-slider" id="insZoom" min="1" max="2" step="0.05" value="${clip.zoom || 1}" />
        </div>
      </div>

      <div class="inspector-group">
        <div class="inspector-label"><span>Color Look</span></div>
        <div class="look-grid">
          ${looks
            .map(
              (lk) => `
              <button class="look-btn ${clip.look === lk.id ? "active" : ""}" data-ins-look="${lk.id}">
                <span class="look-swatch" style="background:linear-gradient(135deg, ${lk.swatch[0]}, ${lk.swatch[1]});"></span>
                <span>${escapeHtml(lk.name)}</span>
              </button>
            `
            )
            .join("")}
        </div>
      </div>

      <div class="inspector-group">
        <div class="inspector-label"><span>Audio &amp; Synced Mic</span><span class="inspector-val">${clip.gain_db > 0 ? "+" : ""}${Number(clip.gain_db || 0).toFixed(1)} dB</span></div>
        <div class="field-row">
          <select class="form-select" id="insAudioSource">
            <option value="">Camera Scratch Audio</option>
            ${audioAssets
              .map(
                (aa) =>
                  `<option value="${aa.id}" ${clip.audio_asset_id === aa.id ? "selected" : ""}>${escapeHtml(aa.role)} · ${escapeHtml(aa.filename)}</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="field-row">
          <input type="range" class="range-slider" id="insGain" min="-24" max="12" step="0.5" value="${clip.gain_db || 0}" />
        </div>
        <div class="field-row-inline">
          <span style="font-size:11.5px;color:var(--text-secondary);">Transition In</span>
          <select class="mini-select" id="insTransition" style="width:120px;">
            ${["cut", "crossfade", "dip_black", "whip"]
              .map((tr) => `<option value="${tr}" ${clip.transition_in === tr ? "selected" : ""}>${tr.replace("_", " ")}</option>`)
              .join("")}
          </select>
        </div>
      </div>
    </div>
  `;

  const patchClip = async (body, msg = "") => {
    try {
      const res = await api.updateClip(proj.id, clip.id, body);
      setProject(res.project);
      player.syncStage(true);
      if (msg) showToast(msg);
    } catch (err) {
      showToast(err.message, true);
    }
  };

  container.querySelectorAll("[data-ins-cam]").forEach((btn) =>
    btn.addEventListener("click", () => patchClip({ asset_id: btn.dataset.insCam }, "Switched camera angle"))
  );
  container.querySelectorAll("[data-ins-framing]").forEach((btn) =>
    btn.addEventListener("click", () => patchClip({ framing: btn.dataset.insFraming }))
  );
  container.querySelectorAll("[data-ins-layout]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const layout = btn.dataset.insLayout;
      const body = { layout };
      if (layout !== "single" && !clip.secondary_asset_id && videoAssets[0]) {
        body.secondary_asset_id = videoAssets[0].id;
      }
      patchClip(body, `Layout → ${layout}`);
    })
  );
  document.getElementById("insSecondaryAsset")?.addEventListener("change", (e) =>
    patchClip({ secondary_asset_id: e.target.value })
  );
  document.getElementById("insZoom")?.addEventListener("change", (e) =>
    patchClip({ zoom: Number(e.target.value) })
  );
  container.querySelectorAll("[data-ins-look]").forEach((btn) =>
    btn.addEventListener("click", () => patchClip({ look: btn.dataset.insLook }))
  );
  document.getElementById("insAudioSource")?.addEventListener("change", (e) =>
    patchClip({ audio_asset_id: e.target.value }, "Switched clip audio source")
  );
  document.getElementById("insGain")?.addEventListener("change", (e) =>
    patchClip({ gain_db: Number(e.target.value) })
  );
  document.getElementById("insTransition")?.addEventListener("change", (e) =>
    patchClip({ transition_in: e.target.value })
  );
}

// ── File Upload Helper ─────────────────────────────────────────────────────

export async function handleFileUploads(fileList) {
  if (!state.project || !fileList?.length) return;
  showToast(`Analyzing ${fileList.length} media file(s) with FFmpeg…`);
  try {
    const res = await api.uploadMedia(state.project.id, fileList);
    setProject(res.project);
    showToast(`Imported ${res.added.length} file(s) — click Auto-Assemble to build the cut`);
  } catch (err) {
    showToast(err.message, true);
  }
}

// ── Modals: Export Studio, AI Settings, Revision History, Local FS Browser ─

export function openExportModal() {
  const proj = state.project;
  if (!proj) return showToast("Open a project first", true);
  const modal = document.getElementById("exportModal");
  const body = document.getElementById("exportModalBody");
  const gpu = state.system?.gpu;
  document.getElementById("exportGpuFooter").innerHTML = `
    <span class="status-dot ${gpu?.accelerated ? "status-dot--gpu" : ""}"></span>
    <span>${escapeHtml(gpu?.gpu_name || "CPU")}</span>
  `;

  const recentExports = [...(proj.exports || [])].reverse().slice(0, 3);
  body.innerHTML = `
    <div class="field-row">
      <label class="inspector-label">Export Formats</label>
      <div style="display:flex;gap:12px;flex-wrap:wrap;font-size:12px;">
        ${["9:16", "16:9", "4:5", "1:1"]
          .map(
            (r) => `
            <label style="display:flex;align-items:center;gap:5px;cursor:pointer;">
              <input type="checkbox" name="expRatio" value="${r}" ${proj.settings.aspect_ratio === r ? "checked" : ""} />
              <span>${r}</span>
            </label>`
          )
          .join("")}
      </div>
    </div>

    <div class="form-grid">
      <div class="field-row">
        <label class="inspector-label">Resolution</label>
        <select class="form-select" id="expRes">
          <option value="720">720p (Fast Preview)</option>
          <option value="1080" selected>1080p Full HD</option>
          <option value="1440">1440p QHD</option>
          <option value="2160">4K UHD</option>
        </select>
      </div>
      <div class="field-row">
        <label class="inspector-label">Frame Rate</label>
        <select class="form-select" id="expFps">
          <option value="24">24 fps (Cinema)</option>
          <option value="30" selected>30 fps (Social Standard)</option>
          <option value="60">60 fps (Smooth)</option>
        </select>
      </div>
      <div class="field-row">
        <label class="inspector-label">Codec</label>
        <select class="form-select" id="expCodec">
          <option value="h264" selected>H.264 (.mp4)</option>
          <option value="hevc">HEVC / H.265 (.mp4)</option>
          <option value="prores">Apple ProRes 422 (.mov)</option>
        </select>
      </div>
      <div class="field-row">
        <label class="inspector-label">Quality</label>
        <select class="form-select" id="expQuality">
          <option value="draft">Draft (Fastest)</option>
          <option value="standard" selected>Standard</option>
          <option value="high">Master High</option>
        </select>
      </div>
    </div>

    <div style="display:flex;flex-wrap:wrap;gap:14px;font-size:12px;">
      <label style="display:flex;align-items:center;gap:5px;"><input type="checkbox" id="expCaptions" checked /> Burn-in Captions</label>
      <label style="display:flex;align-items:center;gap:5px;"><input type="checkbox" id="expNorm" checked /> Loudness Normalize (-14 LUFS)</label>
      <label style="display:flex;align-items:center;gap:5px;"><input type="checkbox" id="expSrt" checked /> .SRT Subtitles</label>
      <label style="display:flex;align-items:center;gap:5px;"><input type="checkbox" id="expFcpxml" checked /> .FCPXML (Resolve / FCP)</label>
      <label style="display:flex;align-items:center;gap:5px;"><input type="checkbox" id="expEdl" /> .EDL (Premiere)</label>
    </div>

    <div id="exportProgressBox" style="display:none;padding:10px;border-radius:8px;background:var(--bg-well);border:1px solid var(--border-hairline);">
      <div class="field-row-inline" style="margin-bottom:6px;">
        <span id="exportPhaseText" style="font-size:12px;font-weight:600;">Queued…</span>
        <span id="exportPctText" style="font-family:var(--font-mono);font-size:11.5px;">0%</span>
      </div>
      <div class="progress-track"><div class="progress-fill" id="exportProgressFill"></div></div>
      <div id="exportResultFiles" style="margin-top:10px;display:flex;flex-direction:column;gap:6px;"></div>
    </div>

    ${
      recentExports.length
        ? `<div>
            <div class="inspector-label">Recent Exports</div>
            ${recentExports
              .map(
                (ex) => `
                <div style="padding:7px 9px;border-radius:7px;background:var(--bg-well);margin-bottom:6px;font-size:11.5px;">
                  <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
                    <strong>${escapeHtml(ex.status.toUpperCase())}</strong>
                    <span style="color:var(--text-muted);">${(ex.files || []).length} file(s)</span>
                  </div>
                  <div style="display:flex;flex-wrap:wrap;gap:6px;">
                    ${(ex.files || [])
                      .map((f) => `<a class="btn btn--sm" href="${f.url}" target="_blank" download="${escapeHtml(f.filename)}">${escapeHtml(f.filename)} (${formatBytes(f.size_bytes)})</a>`)
                      .join("")}
                  </div>
                </div>`
              )
              .join("")}
          </div>`
        : ""
    }
  `;

  modal.classList.add("open");
}

export async function triggerExportRender() {
  const proj = state.project;
  if (!proj) return;
  const ratios = [...document.querySelectorAll('input[name="expRatio"]:checked')].map((el) => el.value);
  if (!ratios.length) return showToast("Select at least one aspect ratio", true);

  const reqBody = {
    aspect_ratios: ratios,
    resolution: Number(document.getElementById("expRes").value),
    fps: Number(document.getElementById("expFps").value),
    codec: document.getElementById("expCodec").value,
    quality: document.getElementById("expQuality").value,
    burn_captions: document.getElementById("expCaptions").checked,
    normalize_audio: document.getElementById("expNorm").checked,
    export_srt: document.getElementById("expSrt").checked,
    export_fcpxml: document.getElementById("expFcpxml").checked,
    export_edl: document.getElementById("expEdl").checked,
  };

  const btn = document.getElementById("btnStartExport");
  const box = document.getElementById("exportProgressBox");
  const phaseEl = document.getElementById("exportPhaseText");
  const pctEl = document.getElementById("exportPctText");
  const fillEl = document.getElementById("exportProgressFill");
  const filesEl = document.getElementById("exportResultFiles");

  btn.disabled = true;
  box.style.display = "block";
  filesEl.innerHTML = "";

  try {
    const startRes = await api.startExport(proj.id, reqBody);
    const expId = startRes.export.id;
    const poll = setInterval(async () => {
      try {
        const st = (await api.getExportStatus(proj.id, expId)).export;
        phaseEl.textContent = st.phase || st.status;
        pctEl.textContent = `${Math.round(st.progress || 0)}%`;
        fillEl.style.width = `${st.progress || 0}%`;

        if (st.status === "completed") {
          clearInterval(poll);
          btn.disabled = false;
          filesEl.innerHTML = (st.files || [])
            .map(
              (f) => `
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;border-radius:6px;background:var(--bg-elevated);">
                <span style="font-family:var(--font-mono);font-size:11px;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(f.filename)} · ${formatBytes(f.size_bytes)}</span>
                <a class="btn btn--primary btn--sm" href="${f.url}" target="_blank" download="${escapeHtml(f.filename)}">Download</a>
              </div>`
            )
            .join("");
          showToast("Export finished!");
          const refreshed = await api.getProject(proj.id);
          setProject(refreshed.project);
        } else if (st.status === "failed") {
          clearInterval(poll);
          btn.disabled = false;
          phaseEl.textContent = `Failed: ${st.error || "Unknown error"}`;
          showToast(st.error || "Export failed", true);
        }
      } catch (err) {
        clearInterval(poll);
        btn.disabled = false;
        showToast(err.message, true);
      }
    }, 550);
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, true);
  }
}

export async function openSettingsModal() {
  const modal = document.getElementById("settingsModal");
  const body = document.getElementById("settingsModalBody");
  const data = await api.getSettings();
  const s = data.settings;
  const providers = data.providers || [];

  body.innerHTML = `
    <div>
      <div class="inspector-label">Detected AI Director Providers</div>
      <div style="display:flex;flex-direction:column;gap:6px;">
        ${providers
          .map(
            (p) => `
            <div class="provider-card">
              <div>
                <strong>${escapeHtml(p.name)}</strong>
                <div style="font-size:11px;color:var(--text-muted);">${escapeHtml(p.detail)}</div>
              </div>
              <span class="status-chip"><span class="status-dot ${p.available ? "status-dot--gpu" : ""}"></span>${p.available ? "Ready" : "Unavailable"}</span>
            </div>`
          )
          .join("")}
      </div>
    </div>

    <div class="form-grid">
      <div class="field-row">
        <label class="inspector-label">Default AI Provider</label>
        <select class="form-select" id="setAiProvider">
          <option value="auto" ${s.ai_provider === "auto" ? "selected" : ""}>Auto (Antigravity → CLI → API → Local)</option>
          ${providers.map((p) => `<option value="${p.id}" ${s.ai_provider === p.id ? "selected" : ""}>${escapeHtml(p.name)}</option>`).join("")}
        </select>
      </div>
      <div class="field-row">
        <label class="inspector-label">Whisper Model (Local STT)</label>
        <select class="form-select" id="setWhisperModel">
          ${["tiny", "base", "small", "medium", "large-v3"].map((m) => `<option value="${m}" ${s.whisper_model === m ? "selected" : ""}>${m}</option>`).join("")}
        </select>
      </div>
      <div class="field-row">
        <label class="inspector-label">Gemini API Key</label>
        <input class="form-input" id="setGeminiKey" type="password" value="${escapeHtml(s.gemini_api_key)}" placeholder="AIza…" />
      </div>
      <div class="field-row">
        <label class="inspector-label">OpenRouter API Key</label>
        <input class="form-input" id="setOpenRouterKey" type="password" value="${escapeHtml(s.openrouter_api_key)}" placeholder="sk-or-…" />
      </div>
      <div class="field-row">
        <label class="inspector-label">OpenAI API Key (Director + Whisper)</label>
        <input class="form-input" id="setOpenAiKey" type="password" value="${escapeHtml(s.openai_api_key)}" placeholder="sk-…" />
      </div>
      <div class="field-row">
        <label class="inspector-label">Ollama URL / Model</label>
        <input class="form-input" id="setOllamaUrl" value="${escapeHtml(s.ollama_url)}" placeholder="http://localhost:11434" />
      </div>
    </div>
  `;
  modal.classList.add("open");
}

export async function saveSettingsFromModal() {
  try {
    const res = await api.patchSettings({
      ai_provider: document.getElementById("setAiProvider").value,
      whisper_model: document.getElementById("setWhisperModel").value,
      gemini_api_key: document.getElementById("setGeminiKey").value,
      openrouter_api_key: document.getElementById("setOpenRouterKey").value,
      openai_api_key: document.getElementById("setOpenAiKey").value,
      ollama_url: document.getElementById("setOllamaUrl").value,
    });
    state.appSettings = res.settings;
    if (state.system) state.system.providers = res.providers;
    document.getElementById("settingsModal").classList.remove("open");
    notify("settings");
    showToast("Saved Studio & AI provider settings");
  } catch (err) {
    showToast(err.message, true);
  }
}

export function openHistoryModal() {
  const proj = state.project;
  if (!proj) return;
  const modal = document.getElementById("historyModal");
  const body = document.getElementById("historyModalBody");
  const revs = proj.revisions || [];

  if (!revs.length) {
    body.innerHTML = `<div class="empty-note">No revisions yet. Auto-Assemble or make an edit to record version history.</div>`;
  } else {
    body.innerHTML = revs
      .map((r, idx) => {
        const current = idx === proj.current_revision_index;
        return `
          <div class="provider-card" style="${current ? "border-color:var(--accent-border);background:var(--accent-soft);" : ""}">
            <div>
              <strong>${escapeHtml(r.label)}</strong>
              <div style="font-size:11px;color:var(--text-secondary);">${escapeHtml(r.summary || r.provider)}</div>
            </div>
            ${
              current
                ? `<span class="cue-pill">Current</span>`
                : `<button class="btn btn--sm" data-restore-rev="${idx}">Restore</button>`
            }
          </div>
        `;
      })
      .reverse()
      .join("");

    body.querySelectorAll("[data-restore-rev]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api.restoreRevision(proj.id, Number(btn.dataset.restoreRev));
          setProject(res.project);
          player.syncStage(true);
          modal.classList.remove("open");
          showToast("Restored revision");
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });
  }
  modal.classList.add("open");
}

// Local Zero-Copy File Browser
let fsCurrentPath = "";
let fsSelectedPaths = new Set();

export async function openFsBrowser(startPath = "") {
  const modal = document.getElementById("fsModal");
  const body = document.getElementById("fsModalBody");
  fsSelectedPaths = new Set();
  document.getElementById("fsSelectedCount").textContent = "0 files selected";

  const loadDir = async (dirPath) => {
    try {
      const data = await api.browseFs(dirPath);
      fsCurrentPath = data.current;
      body.innerHTML = `
        <div style="display:flex;gap:6px;align-items:center;">
          <button class="btn btn--sm" id="btnFsUp" ${data.parent ? "" : "disabled"}>↑ Up</button>
          <input class="form-input" id="fsPathInput" value="${escapeHtml(data.current)}" />
          <button class="btn btn--sm" id="btnFsGo">Go</button>
        </div>
        <div style="max-height:320px;overflow-y:auto;display:flex;flex-direction:column;gap:2px;">
          ${data.entries
            .map(
              (ent) => `
              <div class="fs-entry ${fsSelectedPaths.has(ent.path) ? "selected" : ""}" data-fs-path="${escapeHtml(ent.path)}" data-fs-dir="${ent.is_dir ? "1" : "0"}">
                <span>${ent.is_dir ? "📁" : "🎞"} ${escapeHtml(ent.name)}</span>
                <span style="font-family:var(--font-mono);font-size:10.5px;color:var(--text-muted);">${ent.is_dir ? "Folder" : formatBytes(ent.size)}</span>
              </div>`
            )
            .join("")}
        </div>
      `;
      document.getElementById("btnFsUp")?.addEventListener("click", () => loadDir(data.parent));
      document.getElementById("btnFsGo")?.addEventListener("click", () => loadDir(document.getElementById("fsPathInput").value));
      body.querySelectorAll("[data-fs-path]").forEach((row) => {
        row.addEventListener("click", () => {
          const p = row.dataset.fsPath;
          if (row.dataset.fsDir === "1") {
            loadDir(p);
          } else {
            if (fsSelectedPaths.has(p)) fsSelectedPaths.delete(p);
            else fsSelectedPaths.add(p);
            row.classList.toggle("selected");
            document.getElementById("fsSelectedCount").textContent = `${fsSelectedPaths.size} file(s) selected`;
          }
        });
      });
    } catch (err) {
      showToast(err.message, true);
    }
  };

  modal.classList.add("open");
  await loadDir(startPath);
}

export async function importSelectedFsFiles() {
  if (!state.project || !fsSelectedPaths.size) return showToast("Select at least one media file", true);
  try {
    showToast(`Importing ${fsSelectedPaths.size} local file(s)…`);
    const res = await api.importLocalMedia(state.project.id, [...fsSelectedPaths]);
    document.getElementById("fsModal").classList.remove("open");
    setProject(res.project);
    showToast(`Imported ${res.added.length} local file(s) without copying`);
  } catch (err) {
    showToast(err.message, true);
  }
}
