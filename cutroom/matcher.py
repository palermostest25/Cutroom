"""Multi-take script matching & 5-axis take scoring engine.

Handles both:
1. Transcript-rich matching (fuzzy token/bigram + sequence similarity against script beats)
2. Acoustic VAD + speaker/location/timing fallback when offline without Whisper
3. Sync-group awareness: deduplicates simultaneous multi-cam angles into ONE take with
   selectable `alternate_cameras` and automatically routes to the cleanest synced mic!
"""
from __future__ import annotations

from difflib import SequenceMatcher
import re

from cutroom.models import MediaAsset, ScriptBeat, SyncGroup, TakeCandidate

STOPWORDS = {
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "is", "it", "for", "that", "this", "with", "at", "be",
}


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9']+", text.lower()) if t]


def _text_similarity(script_text: str, spoken_text: str) -> float:
    """Combined token recall, bigram overlap, and sequence ratio (robust to ad-libs & restarts)."""
    if not script_text.strip() or not spoken_text.strip():
        return 0.0
    s_toks = _tokens(script_text)
    t_toks = _tokens(spoken_text)
    if not s_toks or not t_toks:
        return 0.0

    s_content = [w for w in s_toks if w not in STOPWORDS] or s_toks
    t_set = set(t_toks)
    recall = sum(1 for w in s_content if w in t_set) / len(s_content)
    precision = sum(1 for w in t_toks if w in set(s_toks)) / len(t_toks)
    f1 = (2 * recall * precision / (recall + precision)) if (recall + precision) > 0 else 0.0

    s_bi = set(zip(s_toks, s_toks[1:]))
    t_bi = set(zip(t_toks, t_toks[1:]))
    bigram = (len(s_bi & t_bi) / len(s_bi)) if s_bi else recall

    seq = SequenceMatcher(None, " ".join(s_toks), " ".join(t_toks)).ratio()
    return round(min(1.0, 0.45 * f1 + 0.30 * bigram + 0.25 * seq), 3)


def _speaker_affinity(beat_speaker: str, asset_speaker: str, filename: str) -> float:
    bs = beat_speaker.strip().lower()
    if not bs or bs in ("speaker", "voiceover", "narrator", "both", "together", "all"):
        return 0.75
    asp = asset_speaker.strip().lower()
    fn = filename.lower()
    if asp and (bs == asp or bs in asp or asp in bs):
        return 1.0
    if bs in fn:
        return 0.92
    if asp and asp != bs:
        return 0.15
    return 0.55


def _audio_clarity_score(asset: MediaAsset, external_audio: MediaAsset | None) -> float:
    src = external_audio or asset
    snr_norm = max(0.2, min(1.0, (src.snr_db - 6.0) / 28.0))
    # Penalize clipping (> -0.5 dB) or ultra-quiet (< -42 LUFS)
    clip_pen = 0.12 if src.peak_db > -0.4 else 0.0
    quiet_pen = 0.12 if src.lufs < -40.0 else 0.0
    ext_bonus = 0.08 if external_audio is not None else 0.0
    return round(max(0.2, min(1.0, snr_norm - clip_pen - quiet_pen + ext_bonus)), 3)


def _pacing_score(actual_dur: float, target_dur: float) -> float:
    if target_dur <= 0.1:
        return 0.8
    ratio = actual_dur / target_dur
    # Ideal delivery sits between 0.72x and 1.35x of estimated duration
    if 0.72 <= ratio <= 1.35:
        return round(1.0 - abs(1.0 - ratio) * 0.35, 3)
    dist = min(abs(ratio - 0.72), abs(ratio - 1.35))
    return round(max(0.25, 0.85 - dist * 0.45), 3)


def _stumble_penalty(text: str) -> float:
    lower = text.lower()
    pen = 0.0
    for filler in ("wait", "sorry", "again", "take two", "hold on", "mess", "uh ", "um ", "oops", "restart", "cut"):
        if filler in lower:
            pen += 0.16
    # Detect immediate repeated words like "we we are"
    toks = _tokens(lower)
    repeats = sum(1 for a, b in zip(toks, toks[1:]) if a == b and len(a) > 1)
    pen += min(0.24, repeats * 0.08)
    return min(0.45, pen)


def match_takes_to_beats(
    beats: list[ScriptBeat],
    assets: list[MediaAsset],
    sync_groups: list[SyncGroup],
    prefer_external_audio: bool = True,
) -> list[ScriptBeat]:
    """Match all video/audio takes to script beats, ranking candidates on 5 transparent axes."""
    if not beats:
        return beats

    by_id = {a.id: a for a in assets}
    groups_by_id = {g.id: g for g in sync_groups}

    # Build the set of primary video sources to avoid duplicating synced B-Cams as separate takes
    primary_sources: list[MediaAsset] = []
    seen_groups: set[str] = set()
    for asset in assets:
        if asset.kind in ("music", "broll"):
            continue
        if asset.sync_group_id and asset.sync_group_id in groups_by_id:
            if asset.sync_group_id in seen_groups:
                continue
            seen_groups.add(asset.sync_group_id)
            grp = groups_by_id[asset.sync_group_id]
            master = by_id.get(grp.master_asset_id)
            if master:
                primary_sources.append(master)
        elif asset.has_video or asset.has_audio:
            primary_sources.append(asset)

    if not primary_sources:
        return beats

    # Collect all candidate utterance windows from primary sources
    raw_windows: list[dict[str, object]] = []
    for src in primary_sources:
        grp = groups_by_id.get(src.sync_group_id) if src.sync_group_id else None
        ext_audio: MediaAsset | None = None
        alt_cams: list[str] = [src.id]
        if grp:
            if prefer_external_audio and grp.audio_master_id != src.id:
                cand_audio = by_id.get(grp.audio_master_id)
                if cand_audio:
                    ext_audio = cand_audio
            for mem in grp.members:
                m_asset = by_id.get(mem.asset_id)
                if m_asset and m_asset.has_video and m_asset.id not in alt_cams:
                    alt_cams.append(m_asset.id)

        # Prefer speech segments from the audio master if the video master has none
        segs = src.speech_segments
        offset_from_audio = 0.0
        if (not segs or not any(s.text for s in segs)) and ext_audio and ext_audio.speech_segments:
            segs = ext_audio.speech_segments
            # Convert audio_master times back to video master clock
            offset_from_audio = ext_audio.sync_offset_sec - src.sync_offset_sec

        if not segs and src.duration > 0.4:
            raw_windows.append(
                {
                    "asset": src,
                    "ext_audio": ext_audio,
                    "group_id": grp.id if grp else None,
                    "alt_cams": alt_cams,
                    "start": 0.0,
                    "end": round(src.duration, 3),
                    "text": src.transcript or "",
                }
            )
            continue

        for seg in segs:
            s_start = max(0.0, seg.start + offset_from_audio)
            s_end = min(src.duration, seg.end + offset_from_audio)
            if s_end - s_start < 0.35:
                continue
            raw_windows.append(
                {
                    "asset": src,
                    "ext_audio": ext_audio,
                    "group_id": grp.id if grp else None,
                    "alt_cams": alt_cams,
                    "start": round(s_start, 3),
                    "end": round(s_end, 3),
                    "text": seg.text.strip(),
                }
            )

    has_any_transcript = any(bool(w["text"]) for w in raw_windows)
    used_fallback_indices: set[int] = set()

    for beat in beats:
        candidates: list[TakeCandidate] = []
        scored: list[tuple[float, dict[str, object], dict[str, float]]] = []

        for idx, win in enumerate(raw_windows):
            asset: MediaAsset = win["asset"]  # type: ignore[assignment]
            ext_audio: MediaAsset | None = win["ext_audio"]  # type: ignore[assignment]
            spoken: str = str(win["text"])
            dur = float(win["end"]) - float(win["start"])

            sp_score = _speaker_affinity(beat.speaker, asset.speaker, asset.filename)
            aud_score = _audio_clarity_score(asset, ext_audio)
            pace_score = _pacing_score(dur, beat.estimated_duration)
            vis_score = asset.sharpness_score if asset.has_video else 0.55

            if has_any_transcript and spoken:
                raw_sim = _text_similarity(beat.text, spoken)
                pen = _stumble_penalty(spoken)
                fidelity = max(0.0, raw_sim - pen)
                # Filter out clearly unrelated lines
                if raw_sim < 0.24:
                    continue
                total = (
                    0.46 * fidelity
                    + 0.18 * aud_score
                    + 0.14 * pace_score
                    + 0.12 * vis_score
                    + 0.10 * sp_score
                )
            else:
                # Offline VAD fallback: rely on speaker affinity, timing fit, and unused sequential order
                if idx in used_fallback_indices:
                    continue
                fidelity = 0.65
                order_bonus = 0.12 if idx >= beat.index - 1 else 0.0
                total = (
                    0.35 * sp_score
                    + 0.25 * pace_score
                    + 0.20 * aud_score
                    + 0.20 * vis_score
                    + order_bonus
                )

            breakdown = {
                "script": round(fidelity * 100),
                "audio": round(aud_score * 100),
                "pacing": round(pace_score * 100),
                "visual": round(vis_score * 100),
                "speaker": round(sp_score * 100),
            }
            scored.append((round(total * 100, 1), win, breakdown))

        # Sort highest score first
        scored.sort(key=lambda item: item[0], reverse=True)

        # If transcript matching found nothing for a beat, fall back to speaker-matched segments
        if not scored and raw_windows:
            for idx, win in enumerate(raw_windows):
                asset = win["asset"]  # type: ignore[assignment]
                ext_audio = win["ext_audio"]  # type: ignore[assignment]
                sp_score = _speaker_affinity(beat.speaker, asset.speaker, asset.filename)
                aud_score = _audio_clarity_score(asset, ext_audio)
                dur = float(win["end"]) - float(win["start"])
                pace_score = _pacing_score(dur, beat.estimated_duration)
                vis_score = asset.sharpness_score if asset.has_video else 0.55
                total = round((0.40 * sp_score + 0.22 * pace_score + 0.20 * aud_score + 0.18 * vis_score) * 100, 1)
                scored.append(
                    (
                        total,
                        win,
                        {
                            "script": 55,
                            "audio": round(aud_score * 100),
                            "pacing": round(pace_score * 100),
                            "visual": round(vis_score * 100),
                            "speaker": round(sp_score * 100),
                        },
                    )
                )
            scored.sort(key=lambda item: item[0], reverse=True)

        # Keep top 5 distinct takes per beat
        for rank, (score_val, win, breakdown) in enumerate(scored[:5], start=1):
            asset = win["asset"]  # type: ignore[assignment]
            ext_audio = win["ext_audio"]  # type: ignore[assignment]
            alt_cams: list[str] = list(win["alt_cams"])  # type: ignore[arg-type]
            if not has_any_transcript and rank == 1:
                try:
                    used_fallback_indices.add(raw_windows.index(win))
                except ValueError:
                    pass
            cam_tag = f"{asset.role}" + (f" +{len(alt_cams)-1} cam" if len(alt_cams) > 1 else "")
            mic_tag = f" · {ext_audio.role}" if ext_audio else ""
            candidates.append(
                TakeCandidate(
                    beat_id=beat.id,
                    asset_id=asset.id,
                    audio_asset_id=ext_audio.id if ext_audio else None,
                    sync_group_id=win["group_id"],  # type: ignore[arg-type]
                    source_start=float(win["start"]),
                    source_end=float(win["end"]),
                    transcript=str(win["text"]) or beat.text,
                    score=score_val,
                    score_breakdown=breakdown,
                    take_number=rank,
                    label=f"Take {rank} · {cam_tag}{mic_tag}",
                    alternate_cameras=alt_cams,
                )
            )

        beat.takes = candidates
        # Preserve an already-valid user choice; otherwise pick highest-scoring Take 1
        existing_ids = {t.id for t in candidates}
        if beat.selected_take_id not in existing_ids:
            beat.selected_take_id = candidates[0].id if candidates else None

    return beats
