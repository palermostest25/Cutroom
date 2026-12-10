"""Fast GPU-accelerated short-GOP editing proxy generator for buttery-smooth preview & scrubbing.

Camera originals (4K HEVC / ProRes / long-GOP phone MP4s) cause browser decode stalls
and cut-boundary choppiness, especially over LAN from TrueNAS. Cutroom generates a
lightweight 720p H.264 proxy with a 0.5-second keyframe interval (-g 15) cached by
SHA-256 so scrubbing and A/B cut switching are instantaneous, while final exports
always render from the full-resolution originals.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import threading

from cutroom.hardware import encoder_args_for
from cutroom.models import MediaAsset

_proxy_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cutroom-proxy")
_in_flight: set[str] = set()
_lock = threading.Lock()


def proxy_path_for(cache_dir: Path, sha256: str) -> Path:
    return cache_dir / f"{sha256}_proxy.mp4"


def has_proxy(cache_dir: Path, sha256: str) -> bool:
    if not sha256:
        return False
    p = proxy_path_for(cache_dir, sha256)
    return p.exists() and p.stat().st_size > 1024


def generate_proxy(src_path: Path, cache_dir: Path, sha256: str) -> Path | None:
    """Synchronously build a short-GOP 720p H.264 editing proxy using GPU if available."""
    if not src_path.exists() or not sha256:
        return None
    dest = proxy_path_for(cache_dir, sha256)
    if dest.exists() and dest.stat().st_size > 1024:
        return dest

    with _lock:
        if sha256 in _in_flight:
            return None
        _in_flight.add(sha256)

    tmp = cache_dir / f".{sha256}_proxy.tmp.mp4"
    try:
        enc, _, hw_dec = encoder_args_for(codec="h264", quality="draft")
        # Scale down to max 720p on the short/long edge while preserving aspect ratio (even dims)
        vf = "scale='if(gte(iw,ih),min(960,iw),-2)':'if(gte(iw,ih),-2,min(960,ih))',fps=30,format=yuv420p"

        def _build_cmd(use_hw: bool) -> list[str]:
            cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
            if use_hw and hw_dec:
                cmd += [*hw_dec]
            cmd += ["-i", str(src_path), "-vf", vf]
            if use_hw and enc == "h264_videotoolbox":
                cmd += ["-c:v", "h264_videotoolbox", "-q:v", "55", "-g", "15", "-pix_fmt", "yuv420p"]
            elif use_hw and enc == "h264_nvenc":
                cmd += ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "vbr", "-cq", "27", "-g", "15", "-bf", "0", "-pix_fmt", "yuv420p"]
            else:
                cmd += [
                    "-c:v", "libx264", "-preset", "ultrafast", "-tune", "fastdecode",
                    "-crf", "26", "-g", "15", "-keyint_min", "15", "-sc_threshold", "0",
                    "-bf", "0", "-pix_fmt", "yuv420p",
                ]
            cmd += [
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart",
                str(tmp),
            ]
            return cmd

        proc = subprocess.run(_build_cmd(use_hw=True), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=False)
        if proc.returncode != 0:
            proc = subprocess.run(_build_cmd(use_hw=False), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=False)

        if proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 1024:
            tmp.replace(dest)
            return dest
        tmp.unlink(missing_ok=True)
        return None
    except Exception:
        tmp.unlink(missing_ok=True)
        return None
    finally:
        with _lock:
            _in_flight.discard(sha256)


def schedule_proxy_for_asset(asset: MediaAsset, cache_dir: Path) -> None:
    """Queue background proxy generation for any video asset without blocking uploads/imports."""
    if not asset.has_video or not asset.sha256:
        return
    if has_proxy(cache_dir, asset.sha256):
        return
    src = Path(asset.path)
    if src.exists():
        _proxy_pool.submit(generate_proxy, src, cache_dir, asset.sha256)
