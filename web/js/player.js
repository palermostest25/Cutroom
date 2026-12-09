/* Real-Time Synchronized Multi-Track Program Monitor Engine */
import { api } from "./api.js";
import { assetById, formatTimecode, getV1Clips, notify, state } from "./state.js";

class ProgramPlayer {
  constructor() {
    this.vPrimary = document.getElementById("videoPrimary");
    this.vSecondary = document.getElementById("videoSecondary");
    this.vBroll = document.getElementById("videoBroll");
    this.aExtMic = document.getElementById("audioExtMic");
    this.aMusic = document.getElementById("audioMusicBed");

    this.monitorFrame = document.getElementById("monitorFrame");
    this.monitorLayers = document.getElementById("monitorLayers");
    this.monitorEmpty = document.getElementById("monitorEmpty");
    this.monitorClipInfo = document.getElementById("monitorClipInfo");
    this.monitorAudioInfo = document.getElementById("monitorAudioInfo");
    this.titleCardEl = document.getElementById("monitorTitleCard");
    this.subtitleEl = document.getElementById("monitorSubtitle");
    this.timecodeEl = document.getElementById("timecodeReadout");
    this.vuL = document.getElementById("vuL");
    this.vuR = document.getElementById("vuR");
    this.iconPlay = document.getElementById("iconPlay");
    this.iconPause = document.getElementById("iconPause");

    this._raf = null;
    this._lastTs = 0;
    this._activePrimarySrc = "";
    this._activeSecondarySrc = "";
    this._activeBrollSrc = "";
    this._activeExtAudioSrc = "";
    this._activeMusicSrc = "";
    this._currentClipId = null;
  }

  getLookCss(lookId) {
    if (state.bypassLook) return "none";
    const looks = state.system?.looks || [];
    const found = looks.find((l) => l.id === lookId);
    return found?.css_filter || "none";
  }

  dbToGain(db) {
    return Math.max(0, Math.min(1, Math.pow(10, (Number(db) || 0) / 20)));
  }

  syncStage(forceSeek = false) {
    const proj = state.project;
    const v1 = getV1Clips();
    const dur = proj?.timeline?.duration || 0;

    if (proj?.settings?.aspect_ratio) {
      this.monitorFrame.dataset.aspect = proj.settings.aspect_ratio;
    }

    if (!proj || v1.length === 0) {
      this.monitorEmpty.style.display = "flex";
      this.monitorClipInfo.textContent = "PROGRAM · READY";
      this.monitorAudioInfo.textContent = "AUDIO · —";
      this.timecodeEl.innerHTML = `${formatTimecode(0)} <span>/ ${formatTimecode(0)}</span>`;
      this.titleCardEl.classList.remove("visible");
      this.subtitleEl.classList.remove("visible");
      this._pauseAllElements();
      return;
    }

    this.monitorEmpty.style.display = "none";
    const t = Math.max(0, Math.min(dur, state.playhead));
    this.timecodeEl.innerHTML = `${formatTimecode(t)} <span>/ ${formatTimecode(dur)}</span>`;

    // Find active V1 clip at playhead
    let clip = v1.find((c) => t >= c.timeline_start && t < c.timeline_end);
    if (!clip) clip = v1[v1.length - 1];
    const clipChanged = clip.id !== this._currentClipId;
    this._currentClipId = clip.id;

    // 1. Primary Video
    const pUrl = api.mediaUrl(proj.id, clip.asset_id);
    const desiredSrcTime = Math.max(0, clip.source_start + (t - clip.timeline_start));
    if (this._activePrimarySrc !== pUrl) {
      this._activePrimarySrc = pUrl;
      this.vPrimary.src = pUrl;
      this.vPrimary.load();
    }
    this._seekIfNeeded(this.vPrimary, desiredSrcTime, forceSeek || clipChanged);

    // Apply live framing, zoom, pan, and color look
    const lookFilter = this.getLookCss(clip.look);
    this.vPrimary.style.objectFit = clip.framing === "crop" ? "cover" : "contain";
    this.vPrimary.style.filter = lookFilter;
    const zoom = Number(clip.zoom) || 1;
    const tx = -((Number(clip.pan_x) || 0) * 18);
    const ty = -((Number(clip.pan_y) || 0) * 18);
    this.vPrimary.style.transform = `scale(${zoom}) translate(${tx}%, ${ty}%)`;

    // 2. Layout & Secondary Video (Split Screen / PiP)
    const layout = clip.secondary_asset_id && clip.layout !== "single" ? clip.layout : "single";
    this.monitorLayers.dataset.layout = layout;
    if (layout !== "single" && clip.secondary_asset_id) {
      const sUrl = api.mediaUrl(proj.id, clip.secondary_asset_id);
      if (this._activeSecondarySrc !== sUrl) {
        this._activeSecondarySrc = sUrl;
        this.vSecondary.src = sUrl;
        this.vSecondary.load();
      }
      const secAsset = assetById(clip.secondary_asset_id);
      const secTime = secAsset ? Math.min(Math.max(0, secAsset.duration - 0.1), desiredSrcTime) : desiredSrcTime;
      this._seekIfNeeded(this.vSecondary, secTime, forceSeek || clipChanged);
      this.vSecondary.style.filter = lookFilter;
    } else if (!this.vSecondary.paused) {
      this.vSecondary.pause();
    }

    // 3. V2 B-Roll Overlay
    const v2Clip = (proj.timeline.clips || []).find(
      (c) => c.track === "V2" && t >= c.timeline_start && t < c.timeline_end
    );
    if (v2Clip) {
      const bUrl = api.mediaUrl(proj.id, v2Clip.asset_id);
      if (this._activeBrollSrc !== bUrl) {
        this._activeBrollSrc = bUrl;
        this.vBroll.src = bUrl;
        this.vBroll.load();
      }
      const bTime = Math.max(0, v2Clip.source_start + (t - v2Clip.timeline_start));
      this._seekIfNeeded(this.vBroll, bTime, forceSeek);
      this.vBroll.style.filter = this.getLookCss(v2Clip.look);
      this.vBroll.classList.add("active");
    } else {
      this.vBroll.classList.remove("active");
      if (!this.vBroll.paused) this.vBroll.pause();
    }

    // 4. Synced External Mic Audio Routing vs Camera Audio
    const useExt = Boolean(clip.audio_asset_id) && !clip.muted;
    const clipVol = clip.muted ? 0 : this.dbToGain(clip.gain_db);
    if (useExt) {
      this.vPrimary.muted = true;
      const extUrl = api.mediaUrl(proj.id, clip.audio_asset_id);
      if (this._activeExtAudioSrc !== extUrl) {
        this._activeExtAudioSrc = extUrl;
        this.aExtMic.src = extUrl;
        this.aExtMic.load();
      }
      const extTime = Math.max(0, desiredSrcTime + (Number(clip.audio_offset_sec) || 0));
      this._seekIfNeeded(this.aExtMic, extTime, forceSeek || clipChanged);
      this.aExtMic.volume = clipVol;
      this.aExtMic.muted = false;
    } else {
      this.aExtMic.muted = true;
      if (!this.aExtMic.paused) this.aExtMic.pause();
      this.vPrimary.muted = Boolean(clip.muted);
      this.vPrimary.volume = clipVol;
    }

    // 5. A2 Music Bed with live ducking
    const musicClip = (proj.timeline.clips || []).find((c) => c.track === "A2");
    if (musicClip && musicClip.gain_db > -55) {
      const mUrl = api.mediaUrl(proj.id, musicClip.asset_id);
      if (this._activeMusicSrc !== mUrl) {
        this._activeMusicSrc = mUrl;
        this.aMusic.src = mUrl;
        this.aMusic.load();
      }
      const duckedDb = musicClip.gain_db + ((proj.settings?.music_duck_db || -10) * 0.45);
      this.aMusic.volume = this.dbToGain(duckedDb);
      const mAsset = assetById(musicClip.asset_id);
      const mTime = mAsset && mAsset.duration > 0 ? t % mAsset.duration : t;
      this._seekIfNeeded(this.aMusic, mTime, forceSeek);
    } else if (!this.aMusic.paused) {
      this.aMusic.pause();
    }

    // 6. Live Synced Captions & Title Cards
    const caps = proj.timeline.captions || [];
    const capsEnabled = proj.settings?.captions_enabled !== false && proj.settings?.caption_style !== "off";
    const activeTitle = capsEnabled ? caps.find((c) => c.is_title_card && t >= c.start && t <= c.end) : null;
    const activeSub = capsEnabled ? caps.find((c) => !c.is_title_card && t >= c.start && t <= c.end) : null;

    if (activeTitle) {
      this.titleCardEl.textContent = activeTitle.text;
      this.titleCardEl.classList.add("visible");
    } else {
      this.titleCardEl.classList.remove("visible");
    }

    if (activeSub) {
      this.subtitleEl.textContent = activeSub.text;
      this.subtitleEl.dataset.style = activeSub.style || proj.settings?.caption_style || "editorial";
      this.subtitleEl.classList.add("visible");
    } else {
      this.subtitleEl.classList.remove("visible");
    }

    // 7. HUD Badges & VU Meter
    const asset = assetById(clip.asset_id);
    const extAsset = clip.audio_asset_id ? assetById(clip.audio_asset_id) : null;
    const locTxt = clip.location ? ` · ${clip.location}` : "";
    const layoutTxt = layout !== "single" ? ` · ${layout.toUpperCase()}` : "";
    this.monitorClipInfo.textContent = `${clip.label || asset?.filename || "V1"}${locTxt}${layoutTxt}`;
    this.monitorAudioInfo.textContent = extAsset
      ? `MIC · ${extAsset.role} (Synced)`
      : `CAM AUDIO · ${asset?.lufs ?? -18} LUFS`;

    this._updateVuMeter(clip, t);

    // Ensure playback state matches
    if (state.isPlaying) {
      this._playSafe(this.vPrimary);
      if (layout !== "single" && clip.secondary_asset_id) this._playSafe(this.vSecondary);
      if (v2Clip) this._playSafe(this.vBroll);
      if (useExt) this._playSafe(this.aExtMic);
      if (musicClip && musicClip.gain_db > -55) this._playSafe(this.aMusic);
    }
  }

  _seekIfNeeded(mediaEl, targetSec, force = false) {
    if (!mediaEl || !Number.isFinite(targetSec)) return;
    const drift = Math.abs((mediaEl.currentTime || 0) - targetSec);
    if (force || drift > 0.24) {
      try {
        if (mediaEl.readyState >= 1) {
          mediaEl.currentTime = targetSec;
        } else {
          const onMeta = () => {
            try { mediaEl.currentTime = targetSec; } catch (_) {}
          };
          mediaEl.addEventListener("loadedmetadata", onMeta, { once: true });
        }
      } catch (_) {}
    }
  }

  _playSafe(el) {
    if (!el || !el.src) return;
    el.playbackRate = state.playbackRate || 1;
    if (el.paused) {
      const p = el.play();
      if (p && typeof p.catch === "function") p.catch(() => {});
    }
  }

  _pauseAllElements() {
    for (const el of [this.vPrimary, this.vSecondary, this.vBroll, this.aExtMic, this.aMusic]) {
      if (el && !el.paused) el.pause();
    }
    this.vuL.style.width = "4%";
    this.vuR.style.width = "4%";
  }

  _updateVuMeter(clip, t) {
    if (!state.isPlaying || clip.muted) {
      this.vuL.style.width = "4%";
      this.vuR.style.width = "4%";
      return;
    }
    const audioAsset = assetById(clip.audio_asset_id || clip.asset_id);
    const wave = audioAsset?.waveform || [];
    let level = 0.35;
    if (wave.length && audioAsset?.duration > 0) {
      const srcT = clip.source_start + (t - clip.timeline_start);
      const bin = Math.min(wave.length - 1, Math.max(0, Math.floor((srcT / audioAsset.duration) * wave.length)));
      level = wave[bin] || 0.15;
    }
    const jitter = 0.88 + Math.random() * 0.24;
    const pctL = Math.min(96, Math.max(8, Math.round(level * 86 * jitter)));
    const pctR = Math.min(96, Math.max(8, Math.round(level * 82 * (1.9 - jitter))));
    this.vuL.style.width = `${pctL}%`;
    this.vuR.style.width = `${pctR}%`;
  }

  play() {
    const dur = state.project?.timeline?.duration || 0;
    if (dur <= 0) return;
    if (state.playhead >= dur - 0.05) {
      state.playhead = state.inSec != null ? state.inSec : 0;
    }
    state.isPlaying = true;
    this.iconPlay.style.display = "none";
    this.iconPause.style.display = "block";
    this._lastTs = performance.now();
    this.syncStage(true);
    const tick = (now) => {
      if (!state.isPlaying) return;
      const dt = Math.min(0.1, (now - this._lastTs) / 1000) * (state.playbackRate || 1);
      this._lastTs = now;
      state.playhead += dt;

      // Loop within marked In–Out range if both set
      if (state.inSec != null && state.outSec != null && state.outSec > state.inSec + 0.1) {
        if (state.playhead >= state.outSec) {
          state.playhead = state.inSec;
          this.syncStage(true);
        }
      }

      const maxDur = state.project?.timeline?.duration || 0;
      if (state.playhead >= maxDur) {
        state.playhead = maxDur;
        this.pause();
        notify("playhead");
        return;
      }
      this.syncStage(false);
      notify("playhead");
      this._raf = requestAnimationFrame(tick);
    };
    this._raf = requestAnimationFrame(tick);
  }

  pause() {
    state.isPlaying = false;
    state.playbackRate = 1;
    if (this._raf) cancelAnimationFrame(this._raf);
    this._raf = null;
    this.iconPlay.style.display = "block";
    this.iconPause.style.display = "none";
    this._pauseAllElements();
  }

  toggle() {
    if (state.isPlaying) this.pause();
    else this.play();
  }

  seek(sec) {
    const dur = state.project?.timeline?.duration || 0;
    state.playhead = Math.max(0, Math.min(dur, Number(sec) || 0));
    this.syncStage(true);
    notify("playhead");
  }

  jumpCut(direction) {
    const v1 = getV1Clips();
    if (!v1.length) return;
    const t = state.playhead;
    if (direction < 0) {
      const prev = [...v1].reverse().find((c) => c.timeline_start < t - 0.12);
      this.seek(prev ? prev.timeline_start : 0);
    } else {
      const next = v1.find((c) => c.timeline_start > t + 0.08);
      this.seek(next ? next.timeline_start : state.project?.timeline?.duration || 0);
    }
  }
}

export const player = new ProgramPlayer();
