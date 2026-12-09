"""Media probing, waveform extraction, thumbnails, loudness, sharpness, and speech segmentation."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
from typing import Any

import numpy as np
from scipy.ndimage import uniform_filter1d

from cutroom.models import AssetKind, MediaAsset, SpeechSegment

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".mxf"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".aiff", ".aif"}


def _run(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


def file_sha256(path: Path, max_bytes: int = 8 * 1024 * 1024) -> str:
    """Fast content fingerprint using head+tail+size for large video files."""
    h = hashlib.sha256()
    size = path.stat().st_size
    h.update(str(size).encode("utf-8"))
    with path.open("rb") as fh:
        h.update(fh.read(min(size, max_bytes // 2)))
        if size > max_bytes:
            fh.seek(max(0, size - max_bytes // 2))
            h.update(fh.read(max_bytes // 2))
    return h.hexdigest()[:20]


def ffprobe_media(path: Path) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = _run(cmd, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path.name}: {proc.stderr.decode('utf-8', 'replace')[:300]}")
    return json.loads(proc.stdout.decode("utf-8", "replace"))


def extract_mono_pcm(path: Path, sample_rate: int = 8000, max_seconds: float | None = None) -> np.ndarray:
    """Decode audio stream to float32 mono PCM array at target sample rate."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-vn"]
    if max_seconds is not None:
        cmd += ["-t", f"{max_seconds:.2f}"]
    cmd += ["-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "pipe:1"]
    proc = _run(cmd, timeout=90)
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def analyze_audio(
    pcm: np.ndarray,
    sample_rate: int = 8000,
    num_bins: int = 120,
) -> tuple[list[float], float, float, float, list[SpeechSegment]]:
    """Compute waveform peak bins, estimated LUFS, peak dB, SNR dB, and VAD speech segments."""
    if pcm.size < 64:
        return [0.05] * num_bins, -30.0, -20.0, 12.0, []

    abs_pcm = np.abs(pcm)
    peak = float(np.max(abs_pcm))
    peak_db = 20.0 * math.log10(max(peak, 1e-6))

    # Downsampled waveform bins for timeline rendering
    edges = np.linspace(0, pcm.size, num_bins + 1, dtype=int)
    peaks = []
    for i in range(num_bins):
        seg = abs_pcm[edges[i] : max(edges[i] + 1, edges[i + 1])]
        peaks.append(float(np.max(seg)) if seg.size else 0.0)
    max_bin = max(peaks) if peaks else 1.0
    waveform = [round(p / max_bin, 3) if max_bin > 1e-5 else 0.02 for p in peaks]

    # Short-time RMS envelope (25ms frames)
    frame = max(1, int(sample_rate * 0.025))
    n_frames = pcm.size // frame
    if n_frames < 4:
        rms_total = float(np.sqrt(np.mean(pcm * pcm)))
        lufs = round(20.0 * math.log10(max(rms_total, 1e-6)) - 0.7, 1)
        return waveform, lufs, round(peak_db, 1), 15.0, []

    trimmed = pcm[: n_frames * frame].reshape(n_frames, frame)
    rms = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)
    smooth_rms = uniform_filter1d(rms, size=5)

    # Estimate noise floor (15th percentile) and speech level (85th percentile)
    noise_floor = float(np.percentile(smooth_rms, 15))
    speech_level = float(np.percentile(smooth_rms, 85))
    snr_db = round(max(3.0, min(48.0, 20.0 * math.log10(max(speech_level, 1e-5) / max(noise_floor, 1e-6)))), 1)

    active_mask = smooth_rms > max(noise_floor * 2.2, speech_level * 0.16, 0.008)
    active_rms = float(np.sqrt(np.mean(rms[active_mask] ** 2))) if np.any(active_mask) else float(np.sqrt(np.mean(rms**2)))
    lufs = round(max(-60.0, min(0.0, 20.0 * math.log10(max(active_rms, 1e-6)) - 0.7)), 1)

    # Convert active mask into merged speech intervals (bridge brief <0.35s breath pauses)
    dt = frame / sample_rate
    raw_spans: list[list[float]] = []
    in_seg = False
    seg_start = 0.0
    for idx, is_active in enumerate(active_mask):
        t = idx * dt
        if is_active and not in_seg:
            in_seg = True
            seg_start = max(0.0, t - 0.06)
        elif not is_active and in_seg:
            in_seg = False
            raw_spans.append([seg_start, min(pcm.size / sample_rate, t + 0.08)])
    if in_seg:
        raw_spans.append([seg_start, pcm.size / sample_rate])

    merged: list[list[float]] = []
    for sp in raw_spans:
        if merged and sp[0] - merged[-1][1] < 0.38:
            merged[-1][1] = sp[1]
        else:
            merged.append(sp)

    segments = [
        SpeechSegment(start=round(s, 3), end=round(e, 3))
        for s, e in merged
        if (e - s) >= 0.35
    ]
    return waveform, lufs, round(peak_db, 1), snr_db, segments


def estimate_sharpness(path: Path, duration: float) -> float:
    """Measure average edge sharpness from a sampled grayscale frame (0..1)."""
    seek = min(max(0.2, duration * 0.3), max(0.0, duration - 0.2))
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-ss",
        f"{seek:.2f}",
        "-i",
        str(path),
        "-frames:v",
        "1",
        "-vf",
        "scale=160:-2,format=gray",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    proc = _run(cmd, timeout=20)
    if proc.returncode != 0 or len(proc.stdout) < 160 * 40:
        return 0.78
    arr = np.frombuffer(proc.stdout, dtype=np.uint8).astype(np.float32)
    h = len(arr) // 160
    img = arr[: h * 160].reshape(h, 160)
    gx = np.diff(img, axis=1)
    gy = np.diff(img, axis=0)
    energy = float(np.mean(np.abs(gx)) + np.mean(np.abs(gy)))
    # Map typical frame edge energy (4..36) smoothly to 0.45..0.98
    return round(max(0.45, min(0.98, 0.42 + energy / 42.0)), 2)


def generate_visual_previews(path: Path, cache_dir: Path, sha: str, duration: float) -> tuple[str, str]:
    """Generate cached poster JPG and 6-frame timeline filmstrip JPG."""
    poster_name = f"{sha}_poster.jpg"
    strip_name = f"{sha}_strip.jpg"
    poster_path = cache_dir / poster_name
    strip_path = cache_dir / strip_name

    if not poster_path.exists():
        seek = min(max(0.15, duration * 0.2), max(0.0, duration - 0.1))
        _run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-ss",
                f"{seek:.2f}",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-vf",
                "scale=360:-2",
                "-q:v",
                "5",
                str(poster_path),
            ],
            timeout=30,
        )

    if not strip_path.exists():
        fps_sample = max(0.2, 6.0 / max(duration, 1.0))
        _run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-i",
                str(path),
                "-vf",
                f"fps={fps_sample:.4f},scale=160:90:force_original_aspect_ratio=increase,crop=160:90,tile=6x1",
                "-frames:v",
                "1",
                "-q:v",
                "6",
                str(strip_path),
            ],
            timeout=30,
        )

    return (
        f"/api/cache/{poster_name}" if poster_path.exists() else "",
        f"/api/cache/{strip_name}" if strip_path.exists() else "",
    )


def infer_metadata_from_filename(filename: str, has_video: bool, has_audio: bool) -> tuple[AssetKind, str, str, str]:
    """Infer kind, role, speaker, and location hints from descriptive filenames."""
    stem = Path(filename).stem
    lower = stem.lower()

    kind: AssetKind = "video" if has_video else "audio"
    role = "A-Cam" if has_video else "Lav Mic"
    speaker = ""
    location = ""

    if any(k in lower for k in ("music", "bed", "beat", "track", "bgm", "soundtrack", "instrumental", "lofi")):
        kind = "music"
        role = "Music Bed"
    elif any(k in lower for k in ("broll", "b-roll", "b_roll", "cutaway", "insert", "studio_shot", "gear", "desk")):
        kind = "broll" if has_video else "audio"
        role = "B-Roll"
    elif not has_video and has_audio:
        kind = "audio"
        if any(k in lower for k in ("lav", "lapel", "wireless", "rode", "dji")):
            role = "Lav Mic"
        elif any(k in lower for k in ("pod", "shure", "sm7", "boom", "studio", "mic", "vox", "voice")):
            role = "Studio Mic"
        else:
            role = "External Audio"
    else:
        if any(k in lower for k in ("cam_b", "camb", "cam2", "cam_2", "wide", "side", "angle2", "angle_2", "bcam")):
            role = "B-Cam"
        elif any(k in lower for k in ("closeup", "close_up", "tight", "cam_c", "cam3")):
            role = "Close-Up"
        else:
            role = "A-Cam"

    # Location hints (e.g., house_a, house_b, home1, studio)
    loc_match = re.search(r"(house[\s_-]?[a-z0-9]+|studio|office|bedroom|kitchen|desk|remote[\s_-]?[a-z0-9]+)", lower)
    if loc_match:
        location = re.sub(r"[_-]+", " ", loc_match.group(1)).title()

    # Speaker hint: first token before _ or - if it looks like a name (and not a generic camera prefix)
    generic_prefixes = {
        "cam", "cama", "camb", "camera", "vid", "video", "img", "mov", "clip", "take",
        "audio", "mic", "lav", "music", "broll", "b", "shot", "rec", "recording", "pxl", "dsc", "gx",
    }
    tokens = [t for t in re.split(r"[\s_\-]+", stem) if t]
    if tokens and tokens[0].lower() not in generic_prefixes and re.match(r"^[A-Za-z]{2,16}$", tokens[0]):
        if kind not in ("music", "broll"):
            speaker = tokens[0].title()

    return kind, role, speaker, location


def probe_asset(path: Path, cache_dir: Path, overrides: dict[str, Any] | None = None) -> MediaAsset:
    """Fully analyze a local media file into a rich MediaAsset."""
    overrides = overrides or {}
    info = ffprobe_media(path)
    fmt = info.get("format", {})
    streams = info.get("streams", [])

    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    has_video = v_stream is not None
    has_audio = a_stream is not None
    duration = float(fmt.get("duration") or (v_stream or a_stream or {}).get("duration") or 0.0)
    width = int(v_stream.get("width", 0)) if v_stream else 0
    height = int(v_stream.get("height", 0)) if v_stream else 0

    fps = 30.0
    if v_stream and v_stream.get("avg_frame_rate") and "/" in str(v_stream["avg_frame_rate"]):
        num, den = str(v_stream["avg_frame_rate"]).split("/", 1)
        try:
            fps = round(float(num) / max(float(den), 1.0), 2)
        except ValueError:
            fps = 30.0
    if fps <= 0 or fps > 240:
        fps = 30.0

    codec = (v_stream or a_stream or {}).get("codec_name", "")
    sha = file_sha256(path)
    kind, role, speaker, location = infer_metadata_from_filename(path.name, has_video, has_audio)

    waveform: list[float] = [0.05] * 120
    lufs, peak_db, snr_db = -24.0, -6.0, 18.0
    speech_segments: list[SpeechSegment] = []

    if has_audio and duration > 0:
        pcm = extract_mono_pcm(path, sample_rate=8000, max_seconds=min(duration, 600.0))
        waveform, lufs, peak_db, snr_db, speech_segments = analyze_audio(pcm, sample_rate=8000, num_bins=120)

    poster_url, filmstrip_url = ("", "")
    sharpness = 0.82
    if has_video and duration > 0:
        poster_url, filmstrip_url = generate_visual_previews(path, cache_dir, sha, duration)
        sharpness = estimate_sharpness(path, duration)

    return MediaAsset(
        filename=path.name,
        path=str(path.resolve()),
        sha256=sha,
        kind=overrides.get("kind") or kind,
        role=overrides.get("role") or role,
        speaker=overrides.get("speaker") if overrides.get("speaker") is not None else speaker,
        location=overrides.get("location") if overrides.get("location") is not None else location,
        duration=round(duration, 3),
        width=width,
        height=height,
        fps=fps,
        has_video=has_video,
        has_audio=has_audio,
        codec=codec,
        size_bytes=path.stat().st_size,
        lufs=lufs,
        peak_db=peak_db,
        snr_db=snr_db,
        sharpness_score=sharpness,
        poster_url=poster_url,
        filmstrip_url=filmstrip_url,
        waveform=waveform,
        speech_segments=speech_segments,
    )
