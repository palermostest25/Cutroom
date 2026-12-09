"""Intelligent script parser for AI-generated scripts, screenplays, and creator outlines."""
from __future__ import annotations

import re

from cutroom.models import ScriptBeat

SCENE_RE = re.compile(
    r"^(?:#{1,3}\s*(.+)|(?:\*\*|__)?(?:SCENE|SECTION|ACT|PART|BEAT|HOOK|INTRO|OUTRO)\b[:\s-]*(.*?)(?:\*\*|__)?|(?:INT\.|EXT\.)\s+.+)$",
    re.IGNORECASE,
)
SPEAKER_LINE_RE = re.compile(
    r"^(?:\*\*|__)?([A-Z][A-Za-z0-9 &/_'-]{1,28})(?:\s*\(([^)]+)\))?(?:\*\*|__)?\s*:\s*(.*)$"
)
BROLL_RE = re.compile(r"\[(?:B-?ROLL|CUTAWAY|VISUAL|SHOT|INSERT)\s*:\s*([^\]]+)\]", re.IGNORECASE)
TEXT_RE = re.compile(r"\[(?:TEXT|TITLE|CAPTION|ON[- ]SCREEN|SUPER|GFX)\s*:\s*([^\]]+)\]", re.IGNORECASE)
PAREN_DIR_RE = re.compile(r"\(([^)]{2,80})\)")
BRACKET_CUE_RE = re.compile(r"\[([^\]]+)\]")


def _estimate_duration(text: str, energy: str = "normal") -> float:
    words = [w for w in re.findall(r"[A-Za-z0-9']+", text) if w]
    if not words:
        return 2.0
    # Conversational creator delivery ~2.6 words/sec, hook/high ~3.0, calm ~2.2
    wps = {"hook": 3.0, "high": 2.9, "normal": 2.55, "calm": 2.15, "outro": 2.4}.get(energy, 2.55)
    return round(max(1.4, len(words) / wps + 0.35), 2)


def _infer_energy(scene: str, text: str, index: int, direction: str) -> str:
    combined = f"{scene} {direction} {text}".lower()
    if index == 0 or "hook" in scene.lower() or "cold open" in scene.lower():
        return "hook"
    if "outro" in scene.lower() or "cta" in scene.lower() or "subscribe" in combined or "follow" in combined:
        return "outro"
    if any(k in combined for k in ("fast", "hype", "shout", "excited", "drop", "punchline", "laugh", "!")):
        return "high"
    if any(k in combined for k in ("slow", "calm", "serious", "whisper", "pause", "soft")):
        return "calm"
    return "normal"


def _normalize_speaker(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw.strip(" *_-:")).strip()
    if not cleaned:
        return ""
    if cleaned.upper() in {"BOTH", "ALL", "TOGETHER", "VO", "V.O.", "VOICEOVER", "NARRATOR"}:
        return cleaned.title() if cleaned.upper() not in {"VO", "V.O."} else "Voiceover"
    # Title-case ALL CAPS screenplay names while preserving mixed-case names
    return cleaned.title() if cleaned.isupper() else cleaned


def parse_script(raw_script: str) -> list[ScriptBeat]:
    """Parse pasted AI scripts, dialogue sheets, or freeform copy into structured ScriptBeats."""
    if not raw_script or not raw_script.strip():
        return []

    lines = raw_script.replace("\r\n", "\n").split("\n")
    beats: list[ScriptBeat] = []
    current_scene = "Scene 1"
    pending_broll = ""
    pending_text = ""
    pending_direction = ""
    last_speaker = ""

    def append_beat(
        speaker: str,
        spoken_text: str,
        direction: str = "",
        broll: str = "",
        on_screen: str = "",
    ) -> None:
        nonlocal pending_broll, pending_text, pending_direction
        clean_text = spoken_text.strip()
        if not clean_text and not on_screen and not broll:
            return
        idx = len(beats)
        merged_dir = " · ".join(p for p in (pending_direction, direction) if p).strip()
        merged_broll = " / ".join(p for p in (pending_broll, broll) if p).strip()
        merged_onscreen = on_screen or pending_text
        energy = _infer_energy(current_scene, clean_text, idx, merged_dir)
        beats.append(
            ScriptBeat(
                index=idx + 1,
                scene=current_scene,
                speaker=speaker,
                text=clean_text,
                direction=merged_dir,
                broll_cue=merged_broll,
                on_screen_text=merged_onscreen,
                target_energy=energy,  # type: ignore[arg-type]
                estimated_duration=_estimate_duration(clean_text, energy),
            )
        )
        pending_broll = ""
        pending_text = ""
        pending_direction = ""

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line in ("---", "***", "==="):
            continue

        # Strip bullet prefixes like "- " or "1. "
        line = re.sub(r"^(?:[-*•]\s+|\d+\.\s+)", "", line).strip()

        # Check standalone cue lines like [B-ROLL: ...] or [TEXT: ...]
        broll_hits = BROLL_RE.findall(line)
        text_hits = TEXT_RE.findall(line)
        line_without_cues = BROLL_RE.sub("", TEXT_RE.sub("", line)).strip()
        if (broll_hits or text_hits) and not line_without_cues:
            if broll_hits:
                pending_broll = " / ".join(h.strip() for h in broll_hits)
            if text_hits:
                pending_text = " · ".join(h.strip() for h in text_hits)
            continue

        # Scene / section headers
        if line.startswith("#") or re.match(r"^(?:INT\.|EXT\.)\s+", line, re.IGNORECASE):
            current_scene = re.sub(r"^#+\s*", "", line).strip(" *_-")
            continue
        if re.match(r"^(?:\*\*|__)?(?:SCENE|SECTION|HOOK|INTRO|OUTRO|PART)\b[^:]*?(?:\*\*|__)?$", line, re.IGNORECASE):
            current_scene = line.strip(" *_-:")
            continue

        # Speaker: dialogue line
        m = SPEAKER_LINE_RE.match(line)
        if m:
            raw_speaker, paren_dir, dialogue = m.group(1), m.group(2) or "", m.group(3)
            # Guard against timestamps like "0:15: something" or non-speaker prefixes like "B-ROLL: ..."
            upper_sp = raw_speaker.strip().upper()
            if upper_sp in {"B-ROLL", "BROLL", "VISUAL", "SHOT", "CUTAWAY"}:
                pending_broll = dialogue.strip()
                continue
            if upper_sp in {"TEXT", "TITLE", "ON-SCREEN", "CAPTION", "SUPER", "GFX"}:
                pending_text = dialogue.strip()
                continue
            if upper_sp in {"SFX", "MUSIC", "AUDIO", "NOTE", "DIRECTION"}:
                pending_direction = f"{upper_sp}: {dialogue.strip()}"
                continue

            speaker = _normalize_speaker(raw_speaker)
            last_speaker = speaker
            inline_broll = " / ".join(h.strip() for h in BROLL_RE.findall(dialogue))
            inline_text = " · ".join(h.strip() for h in TEXT_RE.findall(dialogue))
            dialogue = BROLL_RE.sub("", TEXT_RE.sub("", dialogue)).strip()
            inline_dirs = PAREN_DIR_RE.findall(dialogue)
            dialogue_clean = PAREN_DIR_RE.sub("", dialogue).strip()
            # Remove surrounding quotation marks if the AI wrapped dialogue in quotes
            if len(dialogue_clean) >= 2 and dialogue_clean[0] == dialogue_clean[-1] and dialogue_clean[0] in ('"', "'"):
                dialogue_clean = dialogue_clean[1:-1].strip()
            direction = " · ".join(d.strip() for d in ([paren_dir] + inline_dirs) if d.strip())
            append_beat(speaker, dialogue_clean, direction=direction, broll=inline_broll, on_screen=inline_text)
            continue

        # Pure stage direction line like "(Both laugh)" or "[Cut to wide]"
        if (line.startswith("(") and line.endswith(")")) or (line.startswith("[") and line.endswith("]")):
            cue = line[1:-1].strip()
            if pending_direction:
                pending_direction += f" · {cue}"
            else:
                pending_direction = cue
            continue

        # Plain narrative / voiceover sentence — split long paragraphs into punchy beats
        inline_broll = " / ".join(h.strip() for h in BROLL_RE.findall(line))
        inline_text = " · ".join(h.strip() for h in TEXT_RE.findall(line))
        clean_line = BROLL_RE.sub("", TEXT_RE.sub("", line)).strip()
        clean_line = BRACKET_CUE_RE.sub("", clean_line).strip()
        if len(clean_line.split()) > 26:
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_line) if s.strip()]
            for i, sent in enumerate(sentences):
                append_beat(
                    last_speaker or "Speaker",
                    sent,
                    broll=inline_broll if i == 0 else "",
                    on_screen=inline_text if i == 0 else "",
                )
        else:
            append_beat(
                last_speaker or "Speaker",
                clean_line,
                broll=inline_broll,
                on_screen=inline_text,
            )

    return beats
