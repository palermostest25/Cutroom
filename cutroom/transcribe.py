"""Pluggable speech-to-text transcription engine (faster-whisper, OpenAI Whisper, SRT, VAD fallback)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from typing import Any

from cutroom.models import MediaAsset, SpeechSegment


def detect_transcription_backends(settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    settings = settings or {}
    has_faster_whisper = importlib.util.find_spec("faster_whisper") is not None
    has_openai_key = bool(settings.get("openai_api_key") or os.environ.get("OPENAI_API_KEY"))
    return [
        {
            "id": "faster_whisper",
            "name": "Local Whisper (faster-whisper)",
            "available": has_faster_whisper,
            "detail": "Offline word-level transcription" if has_faster_whisper else "Install via pip install faster-whisper",
        },
        {
            "id": "openai_whisper",
            "name": "OpenAI Whisper API",
            "available": has_openai_key,
            "detail": "Cloud word-level transcription" if has_openai_key else "Set OpenAI API key in Settings",
        },
        {
            "id": "vad_align",
            "name": "Acoustic VAD + Script Aligner",
            "available": True,
            "detail": "Built-in offline speech detector & script-guided segment matcher",
        },
    ]


def parse_srt(srt_text: str) -> list[SpeechSegment]:
    """Parse SRT/VTT subtitle text into timed SpeechSegments."""
    blocks = re.split(r"\r?\n\s*\r?\n", srt_text.strip())
    segments: list[SpeechSegment] = []
    ts_re = re.compile(
        r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
    )
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if ts_idx < 0:
            continue
        m = ts_re.search(lines[ts_idx])
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = [int(x) for x in m.groups()]
        start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        text = " ".join(lines[ts_idx + 1 :]).strip()
        if text:
            segments.append(SpeechSegment(start=round(start, 3), end=round(end, 3), text=text))
    return segments


def _transcribe_faster_whisper(path: Path, model_size: str = "base") -> list[SpeechSegment]:
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]

    model = WhisperModel(model_size, device="auto", compute_type="int8")
    raw_segments, _ = model.transcribe(str(path), word_timestamps=True, vad_filter=True)
    result: list[SpeechSegment] = []
    for seg in raw_segments:
        words = []
        if getattr(seg, "words", None):
            for w in seg.words:
                words.append({"word": w.word.strip(), "start": round(w.start, 3), "end": round(w.end, 3)})
        text = (seg.text or "").strip()
        if text:
            result.append(
                SpeechSegment(
                    start=round(float(seg.start), 3),
                    end=round(float(seg.end), 3),
                    text=text,
                    confidence=round(max(0.0, min(1.0, 1.0 + float(getattr(seg, "avg_logprob", -0.2)))), 2),
                    words=words,
                )
            )
    return result


def _transcribe_openai_whisper(path: Path, api_key: str) -> list[SpeechSegment]:
    """Upload compressed mono MP3 audio to OpenAI Whisper verbose_json endpoint."""
    with tempfile.TemporaryDirectory(prefix="cutroom-stt-") as td:
        mp3_path = Path(td) / "audio.mp3"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-i",
                str(path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-b:a",
                "48k",
                str(mp3_path),
            ],
            check=True,
            timeout=90,
        )
        boundary = "----CutroomBoundary7MA4YWxkTrZu0gW"
        audio_bytes = mp3_path.read_bytes()
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="model"\r\n\r\nwhisper-1\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="response_format"\r\n\r\nverbose_json\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="audio.mp3"\r\n'
            f"Content-Type: audio/mpeg\r\n\r\n"
        ).encode("utf-8") + audio_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        req = urllib.request.Request(
            "https://api.openai.com/v1/audio/transcriptions",
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        segments: list[SpeechSegment] = []
        for s in payload.get("segments", []):
            text = (s.get("text") or "").strip()
            if text:
                segments.append(
                    SpeechSegment(
                        start=round(float(s.get("start", 0.0)), 3),
                        end=round(float(s.get("end", 0.0)), 3),
                        text=text,
                    )
                )
        return segments


def transcribe_asset(asset: MediaAsset, settings: dict[str, Any] | None = None) -> tuple[list[SpeechSegment], str]:
    """Transcribe a media asset using the best available backend, returning (segments, backend_used)."""
    settings = settings or {}
    if asset.kind in ("music", "broll") or not asset.has_audio:
        return asset.speech_segments, "skipped"

    # If the asset already has transcribed segments with text (e.g., from sidecar SRT, manual edit, or demo metadata), keep them
    if asset.speech_segments and any(seg.text.strip() for seg in asset.speech_segments):
        asset.transcript = " ".join(seg.text.strip() for seg in asset.speech_segments if seg.text.strip())
        return asset.speech_segments, "cached"

    path = Path(asset.path)
    # Check for sidecar .srt or .vtt next to the media file
    for ext in (".srt", ".vtt"):
        sidecar = path.with_suffix(ext)
        if sidecar.exists():
            segs = parse_srt(sidecar.read_text(encoding="utf-8", errors="replace"))
            if segs:
                asset.speech_segments = segs
                asset.transcript = " ".join(s.text for s in segs)
                return segs, "sidecar_srt"

    # Try local faster-whisper if installed
    if importlib.util.find_spec("faster_whisper") is not None:
        try:
            segs = _transcribe_faster_whisper(path, model_size=str(settings.get("whisper_model", "base")))
            if segs:
                asset.speech_segments = segs
                asset.transcript = " ".join(s.text for s in segs)
                return segs, "faster_whisper"
        except Exception:
            pass

    # Try OpenAI Whisper API if configured
    openai_key = settings.get("openai_api_key") or os.environ.get("OPENAI_API_KEY", "")
    if openai_key:
        try:
            segs = _transcribe_openai_whisper(path, openai_key)
            if segs:
                asset.speech_segments = segs
                asset.transcript = " ".join(s.text for s in segs)
                return segs, "openai_whisper"
        except Exception:
            pass

    # Built-in fallback: preserve acoustic VAD speech regions detected during probing
    if not asset.speech_segments and asset.duration > 0:
        asset.speech_segments = [SpeechSegment(start=0.0, end=round(asset.duration, 3), text="")]
    return asset.speech_segments, "vad_align"
