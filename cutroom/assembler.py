"""Non-destructive EDL & multi-track timeline assembler.

Turns matched ScriptBeats + SyncGroups + B-Roll + Music into a polished TimelineState with:
- Best takes sequenced cleanly with pacing-aware silence trimming
- Automatic multi-cam angle cutting on longer takes inside synced rigs
- Split-screen layouts when "Both" speakers share a beat
- Synced external microphone routing + J-cut / L-cut audio overlaps
- Automatic B-roll overlays matched to [B-ROLL: ...] script cues
- Timed captions and title cards on V3 + ducked music bed on A2
"""
from __future__ import annotations

from cutroom.models import (
    CaptionCue,
    EditSettings,
    MediaAsset,
    Project,
    ScriptBeat,
    TakeCandidate,
    TimelineClip,
    TimelineState,
)


def _trim_padding_for_pacing(pacing: str) -> tuple[float, float, float]:
    """Return (lead_in_pad, tail_pad, multicam_split_threshold) in seconds."""
    if pacing == "snappy":
        return 0.04, 0.05, 3.6
    if pacing == "cinematic":
        return 0.18, 0.24, 6.2
    return 0.10, 0.13, 4.8  # conversational


def _pick_broll_asset(cue: str, broll_assets: list[MediaAsset], used_counter: int) -> MediaAsset | None:
    if not broll_assets:
        return None
    cue_l = cue.lower()
    best = None
    best_hits = 0
    for asset in broll_assets:
        hay = f"{asset.filename} {asset.role} {asset.notes}".lower()
        hits = sum(1 for tok in cue_l.split() if len(tok) > 2 and tok in hay)
        if hits > best_hits:
            best_hits = hits
            best = asset
    return best or broll_assets[used_counter % len(broll_assets)]


def _split_caption_chunks(text: str, start: float, end: float, max_words: int = 7) -> list[tuple[float, float, str]]:
    words = text.strip().split()
    if not words:
        return []
    if len(words) <= max_words:
        return [(start, end, text.strip())]
    chunks: list[list[str]] = []
    for i in range(0, len(words), max_words):
        chunks.append(words[i : i + max_words])
    # Merge tiny 1–2 word orphan trailing chunk into the previous chunk
    if len(chunks) >= 2 and len(chunks[-1]) <= 2:
        chunks[-2].extend(chunks.pop())
    total_chars = sum(len(" ".join(c)) for c in chunks) or 1
    dur = max(0.2, end - start)
    cursor = start
    out: list[tuple[float, float, str]] = []
    for idx, ch in enumerate(chunks):
        chunk_str = " ".join(ch)
        share = (len(chunk_str) / total_chars) * dur
        c_end = end if idx == len(chunks) - 1 else round(cursor + share, 3)
        out.append((round(cursor, 3), round(c_end, 3), chunk_str))
        cursor = c_end
    return out


def _audio_offset_between(video_asset: MediaAsset, audio_asset: MediaAsset | None) -> float:
    if not audio_asset or audio_asset.id == video_asset.id:
        return 0.0
    # At video_time t_v, group_time = t_v + video.sync_offset_sec
    # Audio time = group_time - audio.sync_offset_sec = t_v + (video.sync_offset_sec - audio.sync_offset_sec)
    return round(video_asset.sync_offset_sec - audio_asset.sync_offset_sec, 4)


def assemble_timeline(project: Project) -> TimelineState:
    """Build a complete multi-track TimelineState from the project's beats, takes, and settings."""
    settings: EditSettings = project.settings
    by_id = {a.id: a for a in project.assets}
    broll_assets = [a for a in project.assets if a.kind == "broll" and a.has_video]
    music_assets = [a for a in project.assets if a.kind == "music" and a.has_audio]

    lead_pad, tail_pad, split_thresh = _trim_padding_for_pacing(settings.pacing)
    j_cut = round(settings.j_cut_ms / 1000.0, 3)
    l_cut = round(settings.l_cut_ms / 1000.0, 3)

    clips: list[TimelineClip] = []
    captions: list[CaptionCue] = []
    cursor = 0.0
    broll_counter = 0

    included_beats = [b for b in project.beats if b.included]

    # Collect one representative asset per speaker for automatic split-screen on "Both" beats
    speaker_rep: dict[str, MediaAsset] = {}
    for a in project.assets:
        if a.kind == "video" and a.speaker and a.speaker.lower() not in speaker_rep:
            speaker_rep[a.speaker.lower()] = a

    for beat_idx, beat in enumerate(included_beats):
        take: TakeCandidate | None = None
        if beat.selected_take_id:
            take = next((t for t in beat.takes if t.id == beat.selected_take_id), None)
        if not take and beat.takes:
            take = beat.takes[0]
            beat.selected_take_id = take.id
        if not take:
            continue

        primary_asset = by_id.get(take.asset_id)
        if not primary_asset:
            continue

        ext_audio = by_id.get(take.audio_asset_id) if (take.audio_asset_id and settings.prefer_external_audio) else None
        src_start = max(0.0, round(take.source_start - lead_pad, 3))
        src_end = min(primary_asset.duration, round(take.source_end + tail_pad, 3))
        if src_end - src_start < 0.35:
            src_start = max(0.0, take.source_start)
            src_end = min(primary_asset.duration, max(src_start + 0.5, take.source_end))

        clip_dur = round(src_end - src_start, 3)
        beat_start = round(cursor, 3)
        beat_end = round(cursor + clip_dur, 3)

        # Decide whether to split a longer multi-cam beat into an A-Cam -> B-Cam angle cut
        alt_cams = [cid for cid in take.alternate_cameras if cid in by_id]
        do_multicam_split = (
            settings.auto_multicam_cuts
            and len(alt_cams) >= 2
            and clip_dur >= split_thresh
            and beat.speaker.lower() not in ("both", "together")
        )

        # Check if this beat is a "Both / Together" beat across two separate speakers -> split screen!
        layout = "single"
        secondary_id: str | None = None
        if beat.speaker.lower() in ("both", "together") and len(speaker_rep) >= 2:
            other = next((a for a in speaker_rep.values() if a.id != primary_asset.id), None)
            if other:
                layout = "split_v" if settings.aspect_ratio in ("9:16", "4:5") else "split_h"
                secondary_id = other.id

        # Smart framing default: crop vertical/matching footage, smart_fit landscape on 9:16 if wide
        framing = "crop"
        if settings.aspect_ratio == "9:16" and primary_asset.width > primary_asset.height * 1.4:
            framing = "crop"

        if do_multicam_split:
            mid_ratio = 0.56 if beat_idx % 2 == 0 else 0.44
            mid_dur = round(clip_dur * mid_ratio, 3)
            cam_b = by_id[alt_cams[1]]
            # Convert primary source time to cam_b time via sync offsets
            cam_b_delta = primary_asset.sync_offset_sec - cam_b.sync_offset_sec
            b_start = max(0.0, round(src_start + mid_dur + cam_b_delta, 3))
            b_end = min(cam_b.duration, round(src_end + cam_b_delta, 3))
            if b_end - b_start >= 0.8:
                first_clip = TimelineClip(
                    track="V1",
                    beat_id=beat.id,
                    take_id=take.id,
                    asset_id=primary_asset.id,
                    audio_asset_id=ext_audio.id if ext_audio else None,
                    audio_offset_sec=_audio_offset_between(primary_asset, ext_audio),
                    label=f"#{beat.index} {beat.speaker or primary_asset.speaker} · {primary_asset.role}",
                    speaker=beat.speaker or primary_asset.speaker,
                    location=primary_asset.location,
                    source_start=src_start,
                    source_end=round(src_start + mid_dur, 3),
                    timeline_start=beat_start,
                    timeline_end=round(beat_start + mid_dur, 3),
                    framing=framing,
                    layout="single",
                    look=settings.look,
                    j_cut_sec=j_cut if beat_idx > 0 else 0.0,
                    l_cut_sec=0.0,
                    camera_options=alt_cams,
                    caption_text=beat.text,
                    on_screen_text=beat.on_screen_text,
                )
                second_clip = TimelineClip(
                    track="V1",
                    beat_id=beat.id,
                    take_id=take.id,
                    asset_id=cam_b.id,
                    audio_asset_id=ext_audio.id if ext_audio else None,
                    audio_offset_sec=_audio_offset_between(cam_b, ext_audio),
                    label=f"#{beat.index} {beat.speaker or cam_b.speaker} · {cam_b.role}",
                    speaker=beat.speaker or cam_b.speaker,
                    location=cam_b.location,
                    source_start=b_start,
                    source_end=round(b_start + (clip_dur - mid_dur), 3),
                    timeline_start=round(beat_start + mid_dur, 3),
                    timeline_end=beat_end,
                    framing=framing,
                    layout="single",
                    look=settings.look,
                    j_cut_sec=0.0,
                    l_cut_sec=l_cut if beat_idx < len(included_beats) - 1 else 0.0,
                    camera_options=alt_cams,
                    caption_text="",
                    on_screen_text="",
                )
                clips.extend([first_clip, second_clip])
                primary_clip_id = first_clip.id
            else:
                do_multicam_split = False

        if not do_multicam_split:
            clip = TimelineClip(
                track="V1",
                beat_id=beat.id,
                take_id=take.id,
                asset_id=primary_asset.id,
                secondary_asset_id=secondary_id,
                audio_asset_id=ext_audio.id if ext_audio else None,
                audio_offset_sec=_audio_offset_between(primary_asset, ext_audio),
                label=f"#{beat.index} {beat.speaker or primary_asset.speaker} · {primary_asset.role}",
                speaker=beat.speaker or primary_asset.speaker,
                location=primary_asset.location,
                source_start=src_start,
                source_end=src_end,
                timeline_start=beat_start,
                timeline_end=beat_end,
                framing=framing,
                layout=layout,  # type: ignore[arg-type]
                look=settings.look,
                j_cut_sec=j_cut if beat_idx > 0 else 0.0,
                l_cut_sec=l_cut if beat_idx < len(included_beats) - 1 else 0.0,
                camera_options=alt_cams,
                caption_text=beat.text,
                on_screen_text=beat.on_screen_text,
            )
            clips.append(clip)
            primary_clip_id = clip.id

        # Optional B-roll overlay on V2 when script includes a [B-ROLL: ...] cue
        if settings.auto_broll and beat.broll_cue and broll_assets:
            broll = _pick_broll_asset(beat.broll_cue, broll_assets, broll_counter)
            if broll and broll.duration >= 0.6:
                broll_counter += 1
                ov_dur = min(broll.duration, max(1.2, clip_dur * 0.68))
                ov_start = round(beat_start + min(0.35, clip_dur * 0.15), 3)
                ov_end = round(min(beat_end, ov_start + ov_dur), 3)
                clips.append(
                    TimelineClip(
                        track="V2",
                        beat_id=beat.id,
                        asset_id=broll.id,
                        label=f"B-Roll · {beat.broll_cue[:26]}",
                        speaker="B-Roll",
                        source_start=0.0,
                        source_end=round(ov_end - ov_start, 3),
                        timeline_start=ov_start,
                        timeline_end=ov_end,
                        framing="crop",
                        look=settings.look,
                        muted=True,
                        transition_in="crossfade",
                        transition_duration=0.2,
                    )
                )

        # Captions & Title Cards on V3
        if settings.captions_enabled:
            if beat.on_screen_text:
                captions.append(
                    CaptionCue(
                        beat_id=beat.id,
                        clip_id=primary_clip_id,
                        start=beat_start,
                        end=round(min(beat_end, beat_start + 2.4), 3),
                        text=beat.on_screen_text,
                        speaker=beat.speaker,
                        is_title_card=True,
                        style=settings.caption_style,
                    )
                )
            if beat.text:
                for c_start, c_end, chunk_txt in _split_caption_chunks(beat.text, beat_start, beat_end):
                    captions.append(
                        CaptionCue(
                            beat_id=beat.id,
                            clip_id=primary_clip_id,
                            start=c_start,
                            end=c_end,
                            text=chunk_txt,
                            speaker=beat.speaker,
                            is_title_card=False,
                            style=settings.caption_style,
                        )
                    )

        cursor = beat_end

    # Add background music bed on A2 if a music asset exists
    total_dur = round(cursor, 3)
    if music_assets and total_dur > 0.5:
        music = music_assets[0]
        clips.append(
            TimelineClip(
                track="A2",
                asset_id=music.id,
                label=f"Music · {music.filename}",
                speaker="Music",
                source_start=0.0,
                source_end=round(min(music.duration, total_dur), 3),
                timeline_start=0.0,
                timeline_end=total_dur,
                gain_db=settings.music_volume_db,
            )
        )

    return TimelineState(duration=total_dur, clips=clips, captions=captions)


def reflow_v1_timeline(project: Project) -> TimelineState:
    """Recalculate contiguous V1 timeline start/end positions after manual trims, deletes, or splits."""
    v1_clips = sorted(
        [c for c in project.timeline.clips if c.track == "V1"],
        key=lambda c: (c.timeline_start, c.id),
    )
    other_clips = [c for c in project.timeline.clips if c.track != "V1"]

    old_starts: dict[str, float] = {c.id: c.timeline_start for c in v1_clips}
    new_starts: dict[str, float] = {}
    cursor = 0.0
    for clip in v1_clips:
        dur = max(0.25, round(clip.source_end - clip.source_start, 3))
        clip.timeline_start = round(cursor, 3)
        clip.timeline_end = round(cursor + dur, 3)
        new_starts[clip.id] = clip.timeline_start
        cursor = clip.timeline_end

    total_dur = round(cursor, 3)

    # Shift captions tied to moved clips
    for cap in project.timeline.captions:
        if cap.clip_id and cap.clip_id in old_starts and cap.clip_id in new_starts:
            delta = new_starts[cap.clip_id] - old_starts[cap.clip_id]
            cap.start = round(max(0.0, cap.start + delta), 3)
            cap.end = round(min(total_dur, max(cap.start + 0.2, cap.end + delta)), 3)

    # Keep music bed length synced to total duration
    for clip in other_clips:
        if clip.track == "A2":
            clip.timeline_start = 0.0
            clip.timeline_end = total_dur
        elif clip.track == "V2":
            clip.timeline_start = round(min(clip.timeline_start, max(0.0, total_dur - 0.3)), 3)
            clip.timeline_end = round(min(clip.timeline_end, total_dur), 3)

    project.timeline.clips = v1_clips + other_clips
    project.timeline.duration = total_dur
    return project.timeline
