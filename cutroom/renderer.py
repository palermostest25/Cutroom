"""Real FFmpeg render pipeline (multi-aspect, split-screen, external mic sync, loudnorm, ASS captions)
plus NLE interchange exports (Final Cut Pro XML .fcpxml, CMX 3600 .edl, .srt).
"""
from __future__ import annotations

import math
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Callable
import xml.etree.ElementTree as ET

from cutroom.hardware import detect_gpu_capabilities, encoder_args_for
from cutroom.looks import get_look
from cutroom.models import AspectRatio, CaptionCue, ExportRequest, MediaAsset, Project, TimelineClip

ProgressFn = Callable[[float, str], None]

ASPECT_DIMS: dict[tuple[AspectRatio, int], tuple[int, int]] = {
    ("9:16", 720): (720, 1280),
    ("9:16", 1080): (1080, 1920),
    ("9:16", 1440): (1440, 2560),
    ("9:16", 2160): (2160, 3840),
    ("16:9", 720): (1280, 720),
    ("16:9", 1080): (1920, 1080),
    ("16:9", 1440): (2560, 1440),
    ("16:9", 2160): (3840, 2160),
    ("4:5", 720): (720, 900),
    ("4:5", 1080): (1080, 1350),
    ("4:5", 1440): (1440, 1800),
    ("4:5", 2160): (2160, 2700),
    ("1:1", 720): (720, 720),
    ("1:1", 1080): (1080, 1080),
    ("1:1", 1440): (1440, 1440),
    ("1:1", 2160): (2160, 2160),
}


def detect_video_encoder(codec: str = "h264", quality: str = "standard") -> tuple[str, list[str]]:
    """Return verified GPU (VideoToolbox / NVENC) or CPU encoder and flags."""
    enc, flags, _ = encoder_args_for(codec=codec, quality=quality)
    return enc, flags


def _fmt_srt_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - math.floor(sec)) * 1000))
    if ms >= 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - math.floor(sec)) * 100))
    if cs >= 100:
        s += 1
        cs = 0
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _fmt_smpte(sec: float, fps: int = 30) -> str:
    sec = max(0.0, sec)
    total_frames = int(round(sec * fps))
    f = total_frames % fps
    s = (total_frames // fps) % 60
    m = (total_frames // (fps * 60)) % 60
    h = total_frames // (fps * 3600)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


def write_srt(captions: list[CaptionCue], dest: Path) -> Path:
    lines: list[str] = []
    idx = 1
    for cue in sorted(captions, key=lambda c: c.start):
        if cue.is_title_card or not cue.text.strip():
            continue
        lines.append(f"{idx}\n{_fmt_srt_time(cue.start)} --> {_fmt_srt_time(cue.end)}\n{cue.text.strip()}\n")
        idx += 1
    dest.write_text("\n".join(lines), encoding="utf-8")
    return dest


def write_ass(captions: list[CaptionCue], width: int, height: int, dest: Path) -> Path:
    """Generate calibrated ASS subtitle file matching Cutroom's caption presets."""
    scale_ref = min(width, height)
    body_size = max(28, int(scale_ref * 0.056))
    title_size = max(42, int(scale_ref * 0.082))
    margin_v = int(height * (0.16 if height > width else 0.08))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Editorial,DejaVu Sans,{body_size},&H00F4F1E9,&H003C53E0,&H00121417,&H96121417,1,0,0,0,100,100,0.4,0,1,3,1,2,64,64,{margin_v},1
Style: ReelsBold,DejaVu Sans,{int(body_size * 1.15)},&H00FFFFFF,&H003C53E0,&H000D0E10,&HA0000000,1,0,0,0,100,100,0.6,0,1,5,2,2,54,54,{margin_v},1
Style: Minimal,DejaVu Sans,{int(body_size * 0.85)},&H00F5F5F7,&H00CCCCCC,&H00141416,&H80141416,0,0,0,0,100,100,0.2,0,3,2,0,2,72,72,{int(margin_v * 0.7)},1
Style: TitleCard,DejaVu Sans,{title_size},&H00F4F1E9,&H003C53E0,&H00111214,&HA0111214,1,0,0,0,100,100,1.4,0,1,4,2,8,60,60,{int(height * 0.14)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    style_map = {
        "editorial": "Editorial",
        "reels_bold": "ReelsBold",
        "kinetic": "ReelsBold",
        "minimal": "Minimal",
    }
    rows: list[str] = []
    for cue in sorted(captions, key=lambda c: c.start):
        if cue.style == "off" or not cue.text.strip():
            continue
        esc = cue.text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        if cue.is_title_card:
            rows.append(
                f"Dialogue: 2,{_fmt_ass_time(cue.start)},{_fmt_ass_time(cue.end)},TitleCard,,0,0,0,,{esc.upper()}"
            )
        else:
            st = style_map.get(cue.style, "Editorial")
            rows.append(
                f"Dialogue: 1,{_fmt_ass_time(cue.start)},{_fmt_ass_time(cue.end)},{st},{cue.speaker},0,0,0,,{esc}"
            )
    dest.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return dest


def write_edl(project: Project, dest: Path, fps: int = 30) -> Path:
    """Write standard CMX 3600 EDL for DaVinci Resolve / Premiere Pro."""
    by_id = {a.id: a for a in project.assets}
    v1 = sorted([c for c in project.timeline.clips if c.track == "V1"], key=lambda c: c.timeline_start)
    lines = [f"TITLE: {project.name}", "FCM: NON-DROP FRAME", ""]
    for idx, clip in enumerate(v1, start=1):
        asset = by_id.get(clip.asset_id)
        reel = re.sub(r"[^A-Za-z0-9_]", "", Path(asset.filename).stem if asset else f"REEL{idx}")[:8].upper() or f"AX{idx:03d}"
        lines.append(
            f"{idx:03d}  {reel:<8} AA/V  C        "
            f"{_fmt_smpte(clip.source_start, fps)} {_fmt_smpte(clip.source_end, fps)} "
            f"{_fmt_smpte(clip.timeline_start, fps)} {_fmt_smpte(clip.timeline_end, fps)}"
        )
        if asset:
            lines.append(f"* FROM CLIP NAME: {asset.filename}")
        if clip.label:
            lines.append(f"* COMMENT: {clip.label}")
        lines.append("")
    dest.write_text("\n".join(lines), encoding="utf-8")
    return dest


def write_fcpxml(project: Project, dest: Path, fps: int = 30) -> Path:
    """Write Final Cut Pro XML v1.10 (imports directly into DaVinci Resolve and Final Cut Pro)."""
    by_id = {a.id: a for a in project.assets}
    v1 = sorted([c for c in project.timeline.clips if c.track == "V1"], key=lambda c: c.timeline_start)

    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")
    ET.SubElement(
        resources,
        "format",
        id="r1",
        name=f"FFVideoFormat1080p{fps}",
        frameDuration=f"1/{fps}s",
        width="1080" if project.settings.aspect_ratio == "9:16" else "1920",
        height="1920" if project.settings.aspect_ratio == "9:16" else "1080",
    )

    used_assets: dict[str, str] = {}
    for idx, clip in enumerate(v1, start=2):
        if clip.asset_id not in used_assets and clip.asset_id in by_id:
            a = by_id[clip.asset_id]
            rid = f"r{idx}"
            used_assets[clip.asset_id] = rid
            a_el = ET.SubElement(
                resources,
                "asset",
                id=rid,
                name=a.filename,
                start="0s",
                duration=f"{int(round(a.duration * fps))}/{fps}s",
                hasVideo="1" if a.has_video else "0",
                hasAudio="1" if a.has_audio else "0",
            )
            ET.SubElement(a_el, "media-rep", kind="original-media", src=Path(a.path).as_uri())

    lib = ET.SubElement(root, "library")
    evt = ET.SubElement(lib, "event", name=project.name)
    prj = ET.SubElement(evt, "project", name=f"{project.name} (Cutroom)")
    seq = ET.SubElement(
        prj,
        "sequence",
        format="r1",
        duration=f"{int(round(project.timeline.duration * fps))}/{fps}s",
    )
    spine = ET.SubElement(seq, "spine")

    for clip in v1:
        rid = used_assets.get(clip.asset_id)
        if not rid:
            continue
        dur = max(0.2, clip.timeline_end - clip.timeline_start)
        ET.SubElement(
            spine,
            "asset-clip",
            ref=rid,
            name=clip.label or "Clip",
            offset=f"{int(round(clip.timeline_start * fps))}/{fps}s",
            start=f"{int(round(clip.source_start * fps))}/{fps}s",
            duration=f"{int(round(dur * fps))}/{fps}s",
        )

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(dest, encoding="utf-8", xml_declaration=True)
    return dest


def _video_framing_filter(
    clip: TimelineClip,
    target_w: int,
    target_h: int,
    fps: int,
) -> str:
    """Build per-clip video filter string for framing, punch-in zoom, color look, and fps."""
    filters: list[str] = []
    zoom = max(1.0, min(2.2, clip.zoom))
    scaled_w = int(round(target_w * zoom)) // 2 * 2
    scaled_h = int(round(target_h * zoom)) // 2 * 2

    if clip.framing == "bars":
        filters.append(
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
            f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    elif clip.framing == "smart_fit":
        # Smooth centered fit with subtle dark studio matte (kept single-stream safe for per-clip render)
        filters.append(
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
            f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:color=#111214"
        )
    else:
        # Crop to fill + optional zoom & pan
        pan_x_expr = f"(iw-{target_w})/2+({clip.pan_x:.3f})*(iw-{target_w})/2"
        pan_y_expr = f"(ih-{target_h})/2+({clip.pan_y:.3f})*(ih-{target_h})/2"
        filters.append(
            f"scale={scaled_w}:{scaled_h}:force_original_aspect_ratio=increase,"
            f"crop={target_w}:{target_h}:x='max(0,min(iw-{target_w},{pan_x_expr}))':y='max(0,min(ih-{target_h},{pan_y_expr}))'"
        )

    look = get_look(clip.look)
    if look.ffmpeg_filter:
        filters.append(look.ffmpeg_filter)

    filters.append(f"fps={fps},format=yuv420p,setsar=1")
    return ",".join(filters)


def _render_single_segment(
    clip: TimelineClip,
    by_id: dict[str, MediaAsset],
    target_w: int,
    target_h: int,
    fps: int,
    out_path: Path,
    normalize_audio: bool,
    target_lufs: float,
) -> None:
    """Render one V1 timeline clip (with optional split-screen & synced external mic) to an intermediate MP4."""
    asset = by_id[clip.asset_id]
    dur = max(0.25, round(clip.source_end - clip.source_start, 3))
    ext_audio = by_id.get(clip.audio_asset_id) if clip.audio_asset_id else None
    sec_video = by_id.get(clip.secondary_asset_id) if clip.secondary_asset_id else None

    cmd: list[str] = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
    # Input 0: primary video
    cmd += ["-ss", f"{clip.source_start:.3f}", "-t", f"{dur:.3f}", "-i", asset.path]

    next_idx = 1
    sec_idx: int | None = None
    if sec_video and sec_video.has_video and clip.layout in ("split_v", "split_h", "pip"):
        sec_start = min(max(0.0, clip.source_start), max(0.0, sec_video.duration - dur))
        cmd += ["-ss", f"{sec_start:.3f}", "-t", f"{dur:.3f}", "-i", sec_video.path]
        sec_idx = next_idx
        next_idx += 1

    aud_idx: int | None = None
    if ext_audio and ext_audio.has_audio:
        a_start = max(0.0, clip.source_start + clip.audio_offset_sec)
        cmd += ["-ss", f"{a_start:.3f}", "-t", f"{dur:.3f}", "-i", ext_audio.path]
        aud_idx = next_idx
        next_idx += 1

    # Video filter graph
    look = get_look(clip.look)
    look_chain = f",{look.ffmpeg_filter}" if look.ffmpeg_filter else ""
    if sec_idx is not None and clip.layout == "split_v":
        half_h = (target_h // 2) // 2 * 2
        v_fc = (
            f"[0:v]scale={target_w}:{half_h}:force_original_aspect_ratio=increase,crop={target_w}:{half_h}{look_chain}[top];"
            f"[{sec_idx}:v]scale={target_w}:{half_h}:force_original_aspect_ratio=increase,crop={target_w}:{half_h}{look_chain}[bot];"
            f"[top][bot]vstack=inputs=2,scale={target_w}:{target_h},fps={fps},format=yuv420p,setsar=1[vout]"
        )
    elif sec_idx is not None and clip.layout == "split_h":
        half_w = (target_w // 2) // 2 * 2
        v_fc = (
            f"[0:v]scale={half_w}:{target_h}:force_original_aspect_ratio=increase,crop={half_w}:{target_h}{look_chain}[lft];"
            f"[{sec_idx}:v]scale={half_w}:{target_h}:force_original_aspect_ratio=increase,crop={half_w}:{target_h}{look_chain}[rgt];"
            f"[lft][rgt]hstack=inputs=2,scale={target_w}:{target_h},fps={fps},format=yuv420p,setsar=1[vout]"
        )
    elif sec_idx is not None and clip.layout == "pip":
        pip_w = (int(target_w * 0.34)) // 2 * 2
        pip_h = (int(target_h * 0.28)) // 2 * 2
        v_fc = (
            f"[0:v]{_video_framing_filter(clip, target_w, target_h, fps)}[base];"
            f"[{sec_idx}:v]scale={pip_w}:{pip_h}:force_original_aspect_ratio=increase,crop={pip_w}:{pip_h}{look_chain}[pip];"
            f"[base][pip]overlay=W-w-36:36[vout]"
        )
    else:
        v_fc = f"[0:v]{_video_framing_filter(clip, target_w, target_h, fps)}[vout]"

    # Transition in fade
    if clip.transition_in == "dip_black":
        v_fc = v_fc.replace("[vout]", f",fade=t=in:st=0:d={clip.transition_duration:.2f}[vout]")

    # Audio filter graph
    audio_input = f"[{aud_idx}:a]" if aud_idx is not None else ("[0:a]" if asset.has_audio else None)
    if audio_input and not clip.muted:
        a_filters = ["aformat=sample_rates=48000:channel_layouts=stereo", "highpass=f=75"]
        if normalize_audio:
            a_filters.append(f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11")
        if abs(clip.gain_db) > 0.05:
            a_filters.append(f"volume={clip.gain_db:.1f}dB")
        # Gentle 15ms de-click fades at clip boundaries + zero-based monotonic audio PTS
        fade_out_st = max(0.0, dur - 0.02)
        a_filters.append(
            f"afade=t=in:st=0:d=0.015,afade=t=out:st={fade_out_st:.3f}:d=0.015,"
            f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS"
        )
        a_fc = f"{audio_input}{','.join(a_filters)}[aout]"
    else:
        a_fc = f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[aout]"

    # Ensure monotonic zero-based video timestamps so concat never drops/stutters frames at cuts
    v_fc = v_fc.replace("[vout]", ",setpts=PTS-STARTPTS[vout]")

    # Use verified GPU hardware encoder for fast intermediate renders (Apple VideoToolbox / NVIDIA T1000 NVENC)
    seg_enc, seg_flags, hw_dec = encoder_args_for(codec="h264", quality="high")
    if seg_enc == "libx264":
        seg_flags = ["-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p"]

    def _build_cmd(use_hw: bool) -> list[str]:
        base: list[str] = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
        # Input 0: primary video
        if use_hw and hw_dec:
            base += [*hw_dec]
        base += ["-ss", f"{clip.source_start:.3f}", "-t", f"{dur:.3f}", "-i", asset.path]
        if sec_video and sec_video.has_video and clip.layout in ("split_v", "split_h", "pip"):
            sec_start = min(max(0.0, clip.source_start), max(0.0, sec_video.duration - dur))
            if use_hw and hw_dec:
                base += [*hw_dec]
            base += ["-ss", f"{sec_start:.3f}", "-t", f"{dur:.3f}", "-i", sec_video.path]
        if ext_audio and ext_audio.has_audio:
            a_start = max(0.0, clip.source_start + clip.audio_offset_sec)
            base += ["-ss", f"{a_start:.3f}", "-t", f"{dur:.3f}", "-i", ext_audio.path]
        v_enc = seg_enc if use_hw else "libx264"
        v_fl = seg_flags if use_hw else ["-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p"]
        # Uncompressed PCM audio in .mkv avoids AAC 21ms encoder priming gaps at every cut!
        base += [
            "-filter_complex",
            f"{v_fc};{a_fc}",
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-r",
            str(fps),
            "-fps_mode",
            "cfr",
            "-t",
            f"{dur:.3f}",
            "-c:v",
            v_enc,
            *v_fl,
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(out_path),
        ]
        return base

    proc = subprocess.run(_build_cmd(use_hw=True), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=False)
    if proc.returncode != 0 and (hw_dec or seg_enc != "libx264"):
        # Seamless fallback to CPU software encode if a source format isn't supported by GPU hwaccel
        proc = subprocess.run(_build_cmd(use_hw=False), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Segment render failed ({clip.label}): {proc.stderr.decode('utf-8', 'replace')[-400:]}")


def render_project(
    project: Project,
    req: ExportRequest,
    output_dir: Path,
    on_progress: ProgressFn | None = None,
) -> list[dict[str, Any]]:
    """Render the full timeline to one or more aspect ratios + optional SRT/FCPXML/EDL."""
    progress = on_progress or (lambda _p, _m: None)
    output_dir.mkdir(parents=True, exist_ok=True)

    by_id = {a.id: a for a in project.assets}
    v1_clips = sorted([c for c in project.timeline.clips if c.track == "V1"], key=lambda c: c.timeline_start)
    v2_clips = sorted([c for c in project.timeline.clips if c.track == "V2"], key=lambda c: c.timeline_start)
    music_clips = [c for c in project.timeline.clips if c.track == "A2" and c.asset_id in by_id]

    if not v1_clips:
        raise RuntimeError("Timeline has no clips to render. Run Auto-Assemble first.")

    safe_base = re.sub(r"[^A-Za-z0-9._-]+", "_", (req.output_name or project.name or "cutroom_export")).strip("_") or "cutroom_export"
    exported_files: list[dict[str, Any]] = []
    ratios = req.aspect_ratios or [project.settings.aspect_ratio]
    encoder, enc_flags, _ = encoder_args_for(codec=req.codec, quality=req.quality)

    ext = ".mov" if req.codec == "prores" else ".mp4"
    total_steps = len(ratios) * (len(v1_clips) + 2)
    step_done = 0

    for ratio in ratios:
        w, h = ASPECT_DIMS.get((ratio, req.resolution), (1080, 1920))
        ratio_slug = ratio.replace(":", "x")
        out_video = output_dir / f"{safe_base}_{ratio_slug}_{req.resolution}p{ext}"

        with tempfile.TemporaryDirectory(prefix="cutroom-render-", ignore_cleanup_errors=True) as td:
            tmp = Path(td)
            seg_paths: list[Path] = []

            # 1. Render each V1 segment with exact framing, split-screen, look, external mic, loudnorm
            for idx, clip in enumerate(v1_clips):
                progress(min(92.0, (step_done / max(total_steps, 1)) * 90.0), f"Rendering {ratio} · Clip {idx + 1}/{len(v1_clips)}")
                seg_out = tmp / f"seg_{idx:03d}.mkv"
                _render_single_segment(
                    clip,
                    by_id,
                    w,
                    h,
                    req.fps,
                    seg_out,
                    req.normalize_audio,
                    project.settings.target_lufs,
                )
                seg_paths.append(seg_out)
                step_done += 1

            # 2. Concatenate all V1 segments into seamless PCM+H264 master intermediate
            progress(min(94.0, (step_done / max(total_steps, 1)) * 90.0), f"Assembling {ratio} timeline…")
            concat_txt = tmp / "concat.txt"
            concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_paths), encoding="utf-8")
            base_merged = tmp / "base_merged.mkv"
            p_cat = subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(base_merged)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=180,
                check=False,
            )
            if p_cat.returncode != 0:
                raise RuntimeError(f"Concat failed: {p_cat.stderr.decode('utf-8', 'replace')[-300:]}")
            step_done += 1

            # 3. Final finishing pass: overlay V2 B-Roll, mix A2 Music bed with ducking, burn ASS captions
            progress(min(96.0, (step_done / max(total_steps, 1)) * 90.0), f"Finishing {ratio} (B-roll, music mix, captions)…")
            cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(base_merged)]
            input_idx = 1

            v2_inputs: list[tuple[int, TimelineClip]] = []
            for bclip in v2_clips:
                b_asset = by_id.get(bclip.asset_id)
                if b_asset and b_asset.has_video and bclip.timeline_end > bclip.timeline_start + 0.2:
                    bdur = round(bclip.timeline_end - bclip.timeline_start, 3)
                    cmd += ["-ss", f"{bclip.source_start:.3f}", "-t", f"{bdur:.3f}", "-i", b_asset.path]
                    v2_inputs.append((input_idx, bclip))
                    input_idx += 1

            music_idx: int | None = None
            music_gain = project.settings.music_volume_db
            if music_clips and music_gain > -55.0:
                mclip = music_clips[0]
                m_asset = by_id[mclip.asset_id]
                cmd += ["-stream_loop", "-1", "-i", m_asset.path]
                music_idx = input_idx
                music_gain = mclip.gain_db
                input_idx += 1

            filter_parts: list[str] = []
            cur_v = "[0:v]"
            for step_i, (inp_i, bclip) in enumerate(v2_inputs):
                lbl = f"broll_{step_i}"
                nxt = f"vstage_{step_i}"
                b_look = get_look(bclip.look)
                b_look_s = f",{b_look.ffmpeg_filter}" if b_look.ffmpeg_filter else ""
                filter_parts.append(
                    f"[{inp_i}:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}{b_look_s},"
                    f"fps={req.fps},setpts=PTS+{bclip.timeline_start:.3f}/TB[{lbl}]"
                )
                filter_parts.append(
                    f"{cur_v}[{lbl}]overlay=0:0:enable='between(t,{bclip.timeline_start:.3f},{bclip.timeline_end:.3f})':eof_action=pass[{nxt}]"
                )
                cur_v = f"[{nxt}]"

            # Burn-in ASS captions if enabled
            if req.burn_captions and project.settings.captions_enabled and project.timeline.captions:
                ass_path = write_ass(project.timeline.captions, w, h, tmp / "captions.ass")
                escaped_ass = ass_path.as_posix().replace("\\", "/").replace(":", "\\:")
                filter_parts.append(f"{cur_v}ass='{escaped_ass}'[vfinal]")
                cur_v = "[vfinal]"

            # Audio mix with music bed
            if music_idx is not None:
                # Apply effective ducked level so vocals always cut cleanly over music
                effective_music_db = max(-48.0, music_gain + (project.settings.music_duck_db * 0.45))
                filter_parts.append(
                    f"[{music_idx}:a]atrim=0:{project.timeline.duration:.3f},asetpts=PTS-STARTPTS,"
                    f"volume={effective_music_db:.1f}dB,afade=t=in:st=0:d=0.4,"
                    f"afade=t=out:st={max(0.0, project.timeline.duration - 0.8):.3f}:d=0.8[mbed]"
                )
                filter_parts.append("[0:a][mbed]amix=inputs=2:duration=first:normalize=0[afinal]")
                cur_a = "[afinal]"
            else:
                cur_a = "0:a"

            if filter_parts:
                cmd += ["-filter_complex", ";".join(filter_parts), "-map", cur_v, "-map", cur_a]
            else:
                cmd += ["-map", "0:v", "-map", "0:a"]

            cmd += ["-c:v", encoder, *enc_flags, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_video)]
            p_fin = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300, check=False)
            if p_fin.returncode != 0:
                raise RuntimeError(f"Final render failed ({ratio}): {p_fin.stderr.decode('utf-8', 'replace')[-450:]}")

            exported_files.append(
                {
                    "kind": "video",
                    "aspect_ratio": ratio,
                    "filename": out_video.name,
                    "path": str(out_video),
                    "size_bytes": out_video.stat().st_size,
                    "url": f"/api/exports/{project.id}/{out_video.name}",
                }
            )
            step_done += 1

    # Sidecar / NLE Interchange Exports
    if req.export_srt and project.timeline.captions:
        srt_path = write_srt(project.timeline.captions, output_dir / f"{safe_base}.srt")
        exported_files.append(
            {
                "kind": "srt",
                "filename": srt_path.name,
                "path": str(srt_path),
                "size_bytes": srt_path.stat().st_size,
                "url": f"/api/exports/{project.id}/{srt_path.name}",
            }
        )
    if req.export_fcpxml:
        xml_path = write_fcpxml(project, output_dir / f"{safe_base}.fcpxml", fps=req.fps)
        exported_files.append(
            {
                "kind": "fcpxml",
                "filename": xml_path.name,
                "path": str(xml_path),
                "size_bytes": xml_path.stat().st_size,
                "url": f"/api/exports/{project.id}/{xml_path.name}",
            }
        )
    if req.export_edl:
        edl_path = write_edl(project, output_dir / f"{safe_base}.edl", fps=req.fps)
        exported_files.append(
            {
                "kind": "edl",
                "filename": edl_path.name,
                "path": str(edl_path),
                "size_bytes": edl_path.stat().st_size,
                "url": f"/api/exports/{project.id}/{edl_path.name}",
            }
        )

    progress(100.0, "Export complete")
    return exported_files
