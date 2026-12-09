"""Hardware GPU acceleration detector for Apple VideoToolbox (MacBook) & NVIDIA NVENC (T1000/Docker)."""
from __future__ import annotations

from functools import lru_cache
import os
import platform
import shutil
import subprocess
from typing import Any


def _probe_encoder_works(encoder: str, extra_args: list[str] | None = None) -> bool:
    """Run a tiny 0.1s null test encode to guarantee the GPU encoder is truly usable."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:r=24:d=0.1",
        "-c:v",
        encoder,
        *(extra_args or []),
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8, check=False)
        return proc.returncode == 0
    except Exception:
        return False


def _detect_nvidia_gpu_name() -> str:
    if not shutil.which("nvidia-smi"):
        return ""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=4,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass
    return ""


def _detect_mac_chip() -> str:
    if platform.system() != "Darwin":
        return ""
    try:
        proc = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return "Apple Silicon / macOS GPU"


@lru_cache(maxsize=1)
def detect_gpu_capabilities() -> dict[str, Any]:
    """Probe real GPU decode/encode availability once and cache for the process lifetime."""
    forced = os.environ.get("CUTROOM_ENCODER", "auto").strip().lower()
    sys_name = platform.system()

    has_ffmpeg = shutil.which("ffmpeg") is not None
    if not has_ffmpeg:
        return {
            "backend": "cpu",
            "gpu_name": "CPU (FFmpeg not found)",
            "h264_encoder": "libx264",
            "hevc_encoder": "libx265",
            "hwaccel_decode": [],
            "accelerated": False,
        }

    # 1. Apple VideoToolbox (MacBook M1/M2/M3/M4 & Intel Mac)
    if forced in ("auto", "videotoolbox") and sys_name == "Darwin":
        if _probe_encoder_works("h264_videotoolbox", ["-pix_fmt", "yuv420p"]):
            hevc_ok = _probe_encoder_works("hevc_videotoolbox", ["-pix_fmt", "yuv420p"])
            chip = _detect_mac_chip() or "Apple VideoToolbox"
            return {
                "backend": "videotoolbox",
                "gpu_name": f"{chip} (VideoToolbox)",
                "h264_encoder": "h264_videotoolbox",
                "hevc_encoder": "hevc_videotoolbox" if hevc_ok else "libx265",
                "hwaccel_decode": ["-hwaccel", "videotoolbox"],
                "accelerated": True,
            }

    # 2. NVIDIA NVENC (e.g. Quadro T1000 in Docker / Linux / Windows)
    if forced in ("auto", "nvenc"):
        if _probe_encoder_works("h264_nvenc", ["-pix_fmt", "yuv420p"]):
            hevc_ok = _probe_encoder_works("hevc_nvenc", ["-pix_fmt", "yuv420p"])
            gpu_name = _detect_nvidia_gpu_name() or "NVIDIA NVENC GPU"
            return {
                "backend": "nvenc",
                "gpu_name": f"{gpu_name} (NVENC)",
                "h264_encoder": "h264_nvenc",
                "hevc_encoder": "hevc_nvenc" if hevc_ok else "libx265",
                "hwaccel_decode": ["-hwaccel", "cuda"],
                "accelerated": True,
            }

    # 3. Reliable Software CPU fallback
    return {
        "backend": "cpu",
        "gpu_name": "CPU Software (x264/x265)",
        "h264_encoder": "libx264",
        "hevc_encoder": "libx265",
        "hwaccel_decode": [],
        "accelerated": False,
    }


def encoder_args_for(
    codec: str = "h264",
    quality: str = "standard",
    preferred_backend: str = "auto",
) -> tuple[str, list[str], list[str]]:
    """Return (encoder_name, encoder_flags, hwaccel_input_flags) for FFmpeg."""
    if codec == "prores":
        return "prores_ks", ["-profile:v", "2", "-pix_fmt", "yuv422p10le"], []

    caps = detect_gpu_capabilities()
    backend = caps["backend"] if preferred_backend in ("auto", "") else preferred_backend

    # Quality tiers calibrated across VideoToolbox, NVENC (T1000), and libx264/x265
    if backend == "videotoolbox" and caps["backend"] == "videotoolbox":
        if codec == "hevc" and caps["hevc_encoder"] == "hevc_videotoolbox":
            q_val = {"draft": "55", "standard": "68", "high": "80"}.get(quality, "68")
            return "hevc_videotoolbox", ["-q:v", q_val, "-tag:v", "hvc1", "-pix_fmt", "yuv420p"], caps["hwaccel_decode"]
        q_val = {"draft": "58", "standard": "72", "high": "84"}.get(quality, "72")
        return "h264_videotoolbox", ["-q:v", q_val, "-realtime", "0", "-pix_fmt", "yuv420p"], caps["hwaccel_decode"]

    if backend == "nvenc" and caps["backend"] == "nvenc":
        # Tuned for Turing NVENC (Quadro T1000) & newer GPUs
        if codec == "hevc" and caps["hevc_encoder"] == "hevc_nvenc":
            cq = {"draft": "28", "standard": "23", "high": "19"}.get(quality, "23")
            preset = {"draft": "p2", "standard": "p4", "high": "p6"}.get(quality, "p4")
            return "hevc_nvenc", ["-preset", preset, "-rc", "vbr", "-cq", cq, "-b:v", "0", "-tag:v", "hvc1", "-pix_fmt", "yuv420p"], caps["hwaccel_decode"]
        cq = {"draft": "25", "standard": "20", "high": "17"}.get(quality, "20")
        preset = {"draft": "p2", "standard": "p4", "high": "p6"}.get(quality, "p4")
        return "h264_nvenc", ["-preset", preset, "-rc", "vbr", "-cq", cq, "-b:v", "0", "-pix_fmt", "yuv420p"], caps["hwaccel_decode"]

    # Software fallback
    if codec == "hevc":
        crf = {"draft": "27", "standard": "23", "high": "19"}.get(quality, "23")
        preset = {"draft": "veryfast", "standard": "fast", "high": "medium"}.get(quality, "fast")
        return "libx265", ["-preset", preset, "-crf", crf, "-tag:v", "hvc1", "-pix_fmt", "yuv420p"], []

    crf = {"draft": "24", "standard": "19", "high": "16"}.get(quality, "19")
    preset = {"draft": "veryfast", "standard": "fast", "high": "medium"}.get(quality, "fast")
    return "libx264", ["-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p"], []


if __name__ == "__main__":
    import json

    print(json.dumps(detect_gpu_capabilities(), indent=2))

