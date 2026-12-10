/* Zero-Stutter Dual-Deck A/B Pre-Buffering Program Monitor Engine
 *
 * Architecture:
 * - Two stacked primary video decks (A/B) and two synced external-mic audio decks (A/B).
 * - While the active deck plays clip N, the standby deck silently preloads & pre-seeks clip N+1
 *   to its exact `source_start` (using GPU-accelerated short-GOP 720p editing proxies when enabled).
 * - Crossing a cut flips the active compositor layer in 1 frame with zero load/seek stutter.
 * - During playback, the active playing media element's own `currentTime` acts as the master clock
 *   so audio/video never fight a wall-clock timer or micro-stutter from mid-clip re-seeks.
 * - DOM writes (styles, HUD text, captions, VU meters, timecode) are memoized & throttled.
 */
import { api } from "./api.js";
import { assetById, formatTimecode, getV1Clips, notify, state } from "./state.js";

class ProgramPlayer {
  constructor() {
    this.decks = [
      {
        video: document.getElementById("videoPrimaryA"),
        audio: document.getElementById("audioExtMicA"),
        clipId: null,
        vSrc: "",
        aSrc: "",
        preloadedForClipId: null,
      },
      {
        video: document.getElementById("videoPrimaryB"),
        audio: document.getElementById("audioExtMicB"),
        clipId: null,
        vSrc: "",
        aSrc: "",
        preloadedForClipId: null,
      },
    ];
    this.activeIdx = 0;

    this.vSecondary = document.getElementById("videoSecondary");
    this.vBroll = document.getElementById("videoBroll");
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
    this._lastHudTs = 0;
    this._activeSecondarySrc = "";
    this._activeBrollSrc = "";
    this._activeMusicSrc = "";
    this._currentClipId = null;

    // Memoized DOM state to eliminate 60fps layout/style thrash
    this._memo = {
      clipInfo: "",
      audioInfo: "",
      titleText: "",
      titleVisible: false,
      subText: "",
      subStyle: "",
      subVisible: false,
      layout: "single",
      aspect: "9:16",
      tcStr: "",
    };
  }

  get activeDeck() {
    return this.decks[this.activeIdx];
  }

  get standbyDeck() {
    return this.decks[1 - this.activeIdx];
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

  _mediaUrl(projId, assetId, isVideo = true) {
    return api.mediaUrl(projId, assetId, isVideo && state.proxyMode);
  }

  _applyVideoStyle(videoEl, clip) {
    const lookFilter = this.getLookCss(clip.look);
    const fit = clip.framing === "crop" ? "cover" : "contain";
    const zoom = Number(clip.zoom) || 1;
    const tx = -((Number(clip.pan_x) || 0) * 18);
    const ty = -((Number(clip.pan_y) || 0) * 18);
    const transform = `scale(${zoom}) translate(${tx}%, ${ty}%)`;

    if (videoEl.style.objectFit !== fit) videoEl.style.objectFit = fit;
    if (videoEl.style.filter !== lookFilter) videoEl.style.filter = lookFilter;
    if (videoEl.style.transform !== transform) videoEl.style.transform = transform;
  }

  _loadDeck(deck, projId, clip, desiredSrcTime, forceSeek) {
    const pUrl = this._mediaUrl(projId, clip.asset_id, true);
    if (deck.vSrc !== pUrl) {
      deck.vSrc = pUrl;
      deck.video.src = pUrl;
      deck.video.load();
      forceSeek = true;
    }
    this._applyVideoStyle(deck.video, clip);
    this._seekIfNeeded(deck.video, desiredSrcTime, forceSeek, 0.35);

    const useExt = Boolean(clip.audio_asset_id) && !clip.muted;
    if (useExt) {
      const extUrl = this._mediaUrl(projId, clip.audio_asset_id, false);
      if (deck.aSrc !== extUrl) {
        deck.aSrc = extUrl;
        deck.audio.src = extUrl;
        deck.audio.load();
        forceSeek = true;
      }
      const extTime = Math.max(0, desiredSrcTime + (Number(clip.audio_offset_sec) || 0));
      this._seekIfNeeded(deck.audio, extTime, forceSeek, 0.25);
    }
    deck.clipId = clip.id;
  }

  _preCueNextClip(proj, v1, currentIndex) {
    const nextClip = v1[currentIndex + 1];
    const sb = this.standbyDeck;
    if (!nextClip) {
      sb.preloadedForClipId = null;
      return;
    }
    if (sb.preloadedForClipId === nextClip.id) return;

    // Pause & mute standby deck, load next clip, and pre-seek to exact cut-in frame!
    if (!sb.video.paused) sb.video.pause();
    if (!sb.audio.paused) sb.audio.pause();
    sb.video.muted = true;
    sb.audio.muted = true;

    this._loadDeck(sb, proj.id, nextClip, Math.max(0, nextClip.source_start), true);
    sb.preloadedForClipId = nextClip.id;
  }

  _activateDeck(newIdx) {
    if (this.activeIdx === newIdx) return;
    const oldDeck = this.decks[this.activeIdx];
    const nextDeck = this.decks[newIdx];

    // Swap active visibility layer atomically
    nextDeck.video.classList.add("active");
    oldDeck.video.classList.remove("active");

    // Silence & pause old deck immediately
    oldDeck.video.muted = true;
    oldDeck.audio.muted = true;
    if (!oldDeck.video.paused) oldDeck.video.pause();
    if (!oldDeck.audio.paused) oldDeck.audio.pause();
    oldDeck.preloadedForClipId = null;

    this.activeIdx = newIdx;
  }

  syncStage(forceSeek = false) {
    const proj = state.project;
    const v1 = getV1Clips();
    const dur = proj?.timeline?.duration || 0;

    const aspect = proj?.settings?.aspect_ratio || "9:16";
    if (this._memo.aspect !== aspect) {
      this._memo.aspect = aspect;
      this.monitorFrame.dataset.aspect = aspect;
    }

    if (!proj || v1.length === 0) {
      this.monitorEmpty.style.display = "flex";
      this._setHud("PROGRAM · READY", "AUDIO · —");
      this._setTimecode(0, 0);
      this._setCaptions(null, null, "editorial");
      this._pauseAllElements();
      return;
    }

    this.monitorEmpty.style.display = "none";
    const t = Math.max(0, Math.min(dur, state.playhead));

    // Find active V1 clip
    let clipIdx = v1.findIndex((c) => t >= c.timeline_start && t < c.timeline_end);
    if (clipIdx < 0) clipIdx = v1.length - 1;
    const clip = v1[clipIdx];
    const clipChanged = clip.id !== this._currentClipId;
    this._currentClipId = clip.id;

    const desiredSrcTime = Math.max(0, clip.source_start + (t - clip.timeline_start));

    // Zero-stutter Dual-Deck Cut Switch: if standby deck is already pre-cued for this clip, flip!
    if (clipChanged && this.standbyDeck.preloadedForClipId === clip.id && !forceSeek) {
      this._activateDeck(1 - this.activeIdx);
      this._applyVideoStyle(this.activeDeck.video, clip);
      // Only micro-seek if standby drifted >0.18s from cut-in
      this._seekIfNeeded(this.activeDeck.video, desiredSrcTime, false, 0.18);
      if (clip.audio_asset_id && !clip.muted) {
        const extTime = Math.max(0, desiredSrcTime + (Number(clip.audio_offset_sec) || 0));
        this._seekIfNeeded(this.activeDeck.audio, extTime, false, 0.18);
      }
    } else if (clipChanged || forceSeek || this.activeDeck.clipId !== clip.id) {
      this._loadDeck(this.activeDeck, proj.id, clip, desiredSrcTime, forceSeek || clipChanged);
    } else {
      // Mid-clip live style update (e.g. zoom/look tweaked in Inspector)
      this._applyVideoStyle(this.activeDeck.video, clip);
    }

    // Configure audio routing on active deck
    const deck = this.activeDeck;
    const useExt = Boolean(clip.audio_asset_id) && !clip.muted;
    const clipVol = clip.muted ? 0 : this.dbToGain(clip.gain_db);
    if (useExt) {
      deck.video.muted = true;
      deck.audio.muted = false;
      deck.audio.volume = clipVol;
      if (state.isPlaying && !deck.audio.paused && !deck.video.paused) {
        // Keep external mic tightly locked to video (only gently correct if drift > 0.18s)
        const expectedExt = deck.video.currentTime + (Number(clip.audio_offset_sec) || 0);
        if (Math.abs(deck.audio.currentTime - expectedExt) > 0.18 && deck.audio.readyState >= 2) {
          try { deck.audio.currentTime = Math.max(0, expectedExt); } catch (_) {}
        }
      }
    } else {
      deck.audio.muted = true;
      if (!deck.audio.paused) deck.audio.pause();
      deck.video.muted = Boolean(clip.muted);
      deck.video.volume = clipVol;
    }

    // Immediately pre-cue the NEXT clip on the standby deck while current clip plays!
    if (clipChanged || forceSeek) {
      this._preCueNextClip(proj, v1, clipIdx);
    }

    // 2. Layout & Secondary Video (Split Screen / PiP)
    const layout = clip.secondary_asset_id && clip.layout !== "single" ? clip.layout : "single";
    if (this._memo.layout !== layout) {
      this._memo.layout = layout;
      this.monitorLayers.dataset.layout = layout;
    }
    if (layout !== "single" && clip.secondary_asset_id) {
      const sUrl = this._mediaUrl(proj.id, clip.secondary_asset_id, true);
      if (this._activeSecondarySrc !== sUrl) {
        this._activeSecondarySrc = sUrl;
        this.vSecondary.src = sUrl;
        this.vSecondary.load();
      }
      const secAsset = assetById(clip.secondary_asset_id);
      const secTime = secAsset ? Math.min(Math.max(0, secAsset.duration - 0.1), desiredSrcTime) : desiredSrcTime;
      this._seekIfNeeded(this.vSecondary, secTime, forceSeek || clipChanged, 0.35);
      const lookCss = this.getLookCss(clip.look);
      if (this.vSecondary.style.filter !== lookCss) this.vSecondary.style.filter = lookCss;
    } else if (!this.vSecondary.paused) {
      this.vSecondary.pause();
    }

    // 3. V2 B-Roll Overlay
    const v2Clip = (proj.timeline.clips || []).find(
      (c) => c.track === "V2" && t >= c.timeline_start && t < c.timeline_end
    );
    if (v2Clip) {
      const bUrl = this._mediaUrl(proj.id, v2Clip.asset_id, true);
      if (this._activeBrollSrc !== bUrl) {
        this._activeBrollSrc = bUrl;
        this.vBroll.src = bUrl;
        this.vBroll.load();
      }
      const bTime = Math.max(0, v2Clip.source_start + (t - v2Clip.timeline_start));
      this._seekIfNeeded(this.vBroll, bTime, forceSeek, 0.35);
      const bLook = this.getLookCss(v2Clip.look);
      if (this.vBroll.style.filter !== bLook) this.vBroll.style.filter = bLook;
      if (!this.vBroll.classList.contains("active")) this.vBroll.classList.add("active");
    } else {
      if (this.vBroll.classList.contains("active")) this.vBroll.classList.remove("active");
      if (!this.vBroll.paused) this.vBroll.pause();
    }

    // 4. A2 Music Bed with live ducking
    const musicClip = (proj.timeline.clips || []).find((c) => c.track === "A2");
    if (musicClip && musicClip.gain_db > -55) {
      const mUrl = this._mediaUrl(proj.id, musicClip.asset_id, false);
      if (this._activeMusicSrc !== mUrl) {
        this._activeMusicSrc = mUrl;
        this.aMusic.src = mUrl;
        this.aMusic.load();
      }
      const duckedDb = musicClip.gain_db + ((proj.settings?.music_duck_db || -10) * 0.45);
      this.aMusic.volume = this.dbToGain(duckedDb);
      const mAsset = assetById(musicClip.asset_id);
      const mTime = mAsset && mAsset.duration > 0 ? t % mAsset.duration : t;
      this._seekIfNeeded(this.aMusic, mTime, forceSeek, 0.45);
    } else if (!this.aMusic.paused) {
      this.aMusic.pause();
    }

    // 5. Captions & Title Cards (memoized)
    const caps = proj.timeline.captions || [];
    const capsEnabled = proj.settings?.captions_enabled !== false && proj.settings?.caption_style !== "off";
    const activeTitle = capsEnabled ? caps.find((c) => c.is_title_card && t >= c.start && t <= c.end) : null;
    const activeSub = capsEnabled ? caps.find((c) => !c.is_title_card && t >= c.start && t <= c.end) : null;
    this._setCaptions(activeTitle, activeSub, proj.settings?.caption_style || "editorial");

    // 6. HUD Badges (memoized) & throttled Timecode + VU meter
    const asset = assetById(clip.asset_id);
    const extAsset = clip.audio_asset_id ? assetById(clip.audio_asset_id) : null;
    const locTxt = clip.location ? ` · ${clip.location}` : "";
    const layoutTxt = layout !== "single" ? ` · ${layout.toUpperCase()}` : "";
    this._setHud(
      `${clip.label || asset?.filename || "V1"}${locTxt}${layoutTxt}`,
      extAsset ? `MIC · ${extAsset.role} (Synced)` : `CAM AUDIO · ${asset?.lufs ?? -18} LUFS`
    );

    const now = performance.now();
    if (forceSeek || clipChanged || now - this._lastHudTs >= 64) {
      this._lastHudTs = now;
      this._setTimecode(t, dur);
      this._updateVuMeter(clip, t);
    }

    // Keep active media playing smoothly
    if (state.isPlaying) {
      this._playSafe(deck.video);
      if (useExt) this._playSafe(deck.audio);
      if (layout !== "single" && clip.secondary_asset_id) this._playSafe(this.vSecondary);
      if (v2Clip) this._playSafe(this.vBroll);
      if (musicClip && musicClip.gain_db > -55) this._playSafe(this.aMusic);
    }
  }

  _setHud(clipText, audioText) {
    if (this._memo.clipInfo !== clipText) {
      this._memo.clipInfo = clipText;
      this.monitorClipInfo.textContent = clipText;
    }
    if (this._memo.audioInfo !== audioText) {
      this._memo.audioInfo = audioText;
      this.monitorAudioInfo.textContent = audioText;
    }
  }

  _setTimecode(t, dur) {
    const str = `${formatTimecode(t)} / ${formatTimecode(dur)}`;
    if (this._memo.tcStr !== str) {
      this._memo.tcStr = str;
      this.timecodeEl.innerHTML = `${formatTimecode(t)} <span>/ ${formatTimecode(dur)}</span>`;
    }
  }

  _setCaptions(activeTitle, activeSub, fallbackStyle) {
    const tText = activeTitle ? activeTitle.text : "";
    const tVis = Boolean(activeTitle);
    if (this._memo.titleText !== tText) {
      this._memo.titleText = tText;
      this.titleCardEl.textContent = tText;
    }
    if (this._memo.titleVisible !== tVis) {
      this._memo.titleVisible = tVis;
      this.titleCardEl.classList.toggle("visible", tVis);
    }

    const sText = activeSub ? activeSub.text : "";
    const sStyle = activeSub?.style || fallbackStyle;
    const sVis = Boolean(activeSub);
    if (this._memo.subText !== sText) {
      this._memo.subText = sText;
      this.subtitleEl.textContent = sText;
    }
    if (this._memo.subStyle !== sStyle) {
      this._memo.subStyle = sStyle;
      this.subtitleEl.dataset.style = sStyle;
    }
    if (this._memo.subVisible !== sVis) {
      this._memo.subVisible = sVis;
      this.subtitleEl.classList.toggle("visible", sVis);
    }
  }

  _seekIfNeeded(mediaEl, targetSec, force = false, tolerance = 0.3) {
    if (!mediaEl || !Number.isFinite(targetSec)) return;
    if (mediaEl.seeking && !force) return;
    const drift = Math.abs((mediaEl.currentTime || 0) - targetSec);
    if (force || drift > tolerance) {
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
    const rate = state.playbackRate || 1;
    if (el.playbackRate !== rate) el.playbackRate = rate;
    if (el.paused) {
      const p = el.play();
      if (p && typeof p.catch === "function") p.catch(() => {});
    }
  }

  _pauseAllElements() {
    for (const d of this.decks) {
      if (d.video && !d.video.paused) d.video.pause();
      if (d.audio && !d.audio.paused) d.audio.pause();
    }
    for (const el of [this.vSecondary, this.vBroll, this.aMusic]) {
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
    const jitter = 0.9 + Math.random() * 0.2;
    this.vuL.style.width = `${Math.min(96, Math.max(8, Math.round(level * 86 * jitter)))}%`;
    this.vuR.style.width = `${Math.min(96, Math.max(8, Math.round(level * 82 * (1.9 - jitter))))}%`;
  }

  reloadMediaSources() {
    // Called when toggling Proxy / Original mode
    const wasPlaying = state.isPlaying;
    if (wasPlaying) this.pause();
    for (const d of this.decks) {
      d.vSrc = "";
      d.aSrc = "";
      d.clipId = null;
      d.preloadedForClipId = null;
    }
    this._activeSecondarySrc = "";
    this._activeBrollSrc = "";
    this._currentClipId = null;
    this.syncStage(true);
    if (wasPlaying) this.play();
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
      const dt = Math.min(0.08, (now - this._lastTs) / 1000) * (state.playbackRate || 1);
      this._lastTs = now;

      // Media-Clock-Master Sync: derive playhead directly from active playing video clock
      // so audio & video never fight a separate timer or stutter mid-clip!
      const v1 = getV1Clips();
      const curClip = v1.find((c) => c.id === this._currentClipId);
      const vEl = this.activeDeck.video;
      if (curClip && vEl && !vEl.paused && !vEl.seeking && vEl.readyState >= 3) {
        const mediaTimelinePos = curClip.timeline_start + (vEl.currentTime - curClip.source_start);
        if (mediaTimelinePos >= curClip.timeline_start - 0.05 && mediaTimelinePos <= curClip.timeline_end + 0.15) {
          state.playhead = Math.max(state.playhead, mediaTimelinePos);
        } else {
          state.playhead += dt;
        }
      } else {
        // Gentle fallback while a clip finishes buffering its first frame
        state.playhead += dt * 0.5;
      }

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
