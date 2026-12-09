"""AI Director — turn plain-language revision notes ('hey, we don't like this bit') into timeline patches.

Supported providers (in auto-detection priority):
1. Antigravity Python SDK (`google-antigravity`) or Antigravity CLI (`agy`)
2. Claude Code CLI (`claude`) — uses existing subscription
3. Codex CLI (`codex`) — uses existing subscription
4. Gemini REST API (`GEMINI_API_KEY`)
5. OpenRouter API (`OPENROUTER_API_KEY`)
6. OpenAI API (`OPENAI_API_KEY`)
7. Ollama local LLM (`http://localhost:11434`)
8. Built-in Local Smart Director (zero-dependency deterministic NLP fallback — always available!)
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any

from cutroom.assembler import assemble_timeline, reflow_v1_timeline
from cutroom.looks import LOOKS
from cutroom.models import Project, TimelineClip

DIRECTOR_SYSTEM_PROMPT = """You are the AI Director inside Cutroom, a script-driven multi-cam, multi-take video editor.
The user will give you a plain-language revision note (e.g., "swap beat 2 to the other take",
"tighten the pacing", "cut to the wide camera at 0:08", "punch in 15% on this reaction",
"make this bit split screen", "drop the music volume", "change the look to Kodak Warm",
"delete beat 4", "change the on-screen title to WE ARE TRADES").

You receive a compact JSON snapshot of the project (beats with candidate takes, clips on V1/V2/A2,
available cameras & looks, current settings, and the user's selected scope).
Return ONLY a valid JSON object matching this exact schema:
{
  "summary": "1-2 crisp sentences explaining what you changed and why.",
  "operations": [
    // Supported ops (use exact IDs from the project snapshot):
    {"op": "swap_take", "beat_id": "...", "take_id": "..."},
    {"op": "switch_camera", "clip_id": "...", "asset_id": "..."},
    {"op": "trim_clip", "clip_id": "...", "start_delta": 0.0, "end_delta": -0.3},
    {"op": "delete_clip", "clip_id": "..."},
    {"op": "split_clip", "clip_id": "...", "at_timeline_sec": 5.2, "second_camera_asset_id": null},
    {"op": "set_framing", "clip_id": "...", "framing": "crop|smart_fit|bars", "zoom": 1.15, "pan_x": 0.0, "pan_y": 0.0},
    {"op": "set_layout", "clip_id": "...", "layout": "single|split_v|split_h|pip", "secondary_asset_id": "..."},
    {"op": "set_look", "clip_id": null, "look": "natural|studio_crisp|film_warm|cool_slate|vintage_16mm|vivid_social|editorial_mono"},
    {"op": "set_audio", "clip_id": null, "gain_db": 2.0, "music_volume_db": -22.0, "music_duck_db": -12.0},
    {"op": "set_pacing", "pacing": "snappy|conversational|cinematic", "j_cut_ms": 140, "l_cut_ms": 120},
    {"op": "set_aspect", "aspect_ratio": "9:16|16:9|4:5|1:1"},
    {"op": "update_caption", "beat_id": "...", "caption_text": "...", "on_screen_text": "...", "caption_style": "editorial|reels_bold|minimal|kinetic|off"},
    {"op": "set_transition", "clip_id": "...", "transition_in": "cut|crossfade|dip_black|whip", "duration": 0.25}
  ]
}
Keep operations minimal, accurate, and directly faithful to the user's note."""


def _find_cli(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    home = Path.home()
    candidates = [
        home / ".local" / "bin" / name,
        home / ".npm-global" / "bin" / name,
        home / ".bun" / "bin" / name,
        Path("/usr/local/bin") / name,
        Path("/opt/homebrew/bin") / name,
        Path("/opt/antigravity/bin") / name,
    ]
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def detect_providers(app_settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Inspect which AI Director providers are installed or configured on this machine."""
    s = app_settings or {}
    has_agy_sdk = _has_module("google.antigravity")
    agy_cli = _find_cli("agy")
    claude_cli = _find_cli("claude")
    codex_cli = _find_cli("codex")
    has_gemini = bool(s.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY"))
    has_openrouter = bool(s.get("openrouter_api_key") or os.environ.get("OPENROUTER_API_KEY"))
    has_openai = bool(s.get("openai_api_key") or os.environ.get("OPENAI_API_KEY"))

    # Quick probe for Ollama (non-blocking 0.35s timeout)
    ollama_url = str(s.get("ollama_url") or "http://localhost:11434").rstrip("/")
    has_ollama = False
    try:
        with urllib.request.urlopen(f"{ollama_url}/api/tags", timeout=0.35) as resp:
            has_ollama = resp.status == 200
    except Exception:
        has_ollama = False

    return [
        {
            "id": "antigravity",
            "name": "Antigravity",
            "kind": "sdk_or_cli",
            "available": bool(has_agy_sdk or agy_cli),
            "detail": (
                "google-antigravity SDK ready"
                if has_agy_sdk
                else ("agy CLI detected" if agy_cli else "Install google-antigravity SDK or agy CLI")
            ),
        },
        {
            "id": "claude",
            "name": "Claude Code CLI",
            "kind": "cli",
            "available": bool(claude_cli),
            "detail": f"Detected at {claude_cli}" if claude_cli else "Install Claude Code CLI",
        },
        {
            "id": "codex",
            "name": "Codex CLI",
            "kind": "cli",
            "available": bool(codex_cli),
            "detail": f"Detected at {codex_cli}" if codex_cli else "Install Codex CLI",
        },
        {
            "id": "gemini",
            "name": "Google Gemini API",
            "kind": "api",
            "available": has_gemini,
            "detail": f"Model: {s.get('gemini_model', 'gemini-2.5-flash')}" if has_gemini else "Add GEMINI_API_KEY in Settings",
        },
        {
            "id": "openrouter",
            "name": "OpenRouter",
            "kind": "api",
            "available": has_openrouter,
            "detail": f"Model: {s.get('openrouter_model', 'google/gemini-2.5-flash')}" if has_openrouter else "Add OPENROUTER_API_KEY in Settings",
        },
        {
            "id": "openai",
            "name": "OpenAI API",
            "kind": "api",
            "available": has_openai,
            "detail": f"Model: {s.get('openai_model', 'gpt-4o-mini')}" if has_openai else "Add OPENAI_API_KEY in Settings",
        },
        {
            "id": "ollama",
            "name": "Ollama (Local LLM)",
            "kind": "local",
            "available": has_ollama,
            "detail": f"{s.get('ollama_model', 'llama3.2')} at {ollama_url}" if has_ollama else "Start Ollama locally",
        },
        {
            "id": "local",
            "name": "Cutroom Smart Director (Offline)",
            "kind": "builtin",
            "available": True,
            "detail": "Built-in deterministic NLP editor — works instantly without API keys",
        },
    ]


def _extract_json_block(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if fence:
        raw = fence.group(1)
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            raw = raw[start : end + 1]
    return json.loads(raw)


def _build_project_context(project: Project, scope: dict[str, Any]) -> dict[str, Any]:
    assets_summary = [
        {
            "id": a.id,
            "filename": a.filename,
            "kind": a.kind,
            "role": a.role,
            "speaker": a.speaker,
            "location": a.location,
            "duration": a.duration,
            "sync_group_id": a.sync_group_id,
        }
        for a in project.assets
    ]
    beats_summary = [
        {
            "id": b.id,
            "index": b.index,
            "speaker": b.speaker,
            "text": b.text,
            "on_screen_text": b.on_screen_text,
            "selected_take_id": b.selected_take_id,
            "takes": [
                {
                    "id": t.id,
                    "take_number": t.take_number,
                    "label": t.label,
                    "score": t.score,
                    "asset_id": t.asset_id,
                    "transcript": t.transcript[:120],
                    "alternate_cameras": t.alternate_cameras,
                }
                for t in b.takes
            ],
        }
        for b in project.beats
    ]
    clips_summary = [
        {
            "id": c.id,
            "track": c.track,
            "beat_id": c.beat_id,
            "asset_id": c.asset_id,
            "label": c.label,
            "speaker": c.speaker,
            "timeline_start": c.timeline_start,
            "timeline_end": c.timeline_end,
            "framing": c.framing,
            "layout": c.layout,
            "zoom": c.zoom,
            "look": c.look,
            "gain_db": c.gain_db,
            "camera_options": c.camera_options,
        }
        for c in project.timeline.clips
    ]
    return {
        "project_name": project.name,
        "duration": project.timeline.duration,
        "settings": project.settings.model_dump(mode="json"),
        "available_looks": list(LOOKS.keys()),
        "scope": scope,
        "assets": assets_summary,
        "beats": beats_summary,
        "clips": clips_summary,
    }


# ── External AI Provider Runners ────────────────────────────────────────────


def _call_antigravity(prompt_payload: str) -> dict[str, Any]:
    """Run revision request via google-antigravity Python SDK or `agy` CLI."""
    if _has_module("google.antigravity"):
        async def _run_sdk() -> str:
            from google.antigravity import Agent, LocalAgentConfig  # type: ignore[import-not-found]

            config = LocalAgentConfig(system_instructions=DIRECTOR_SYSTEM_PROMPT)
            chunks: list[str] = []
            async with Agent(config) as agent:
                response = await agent.chat(prompt_payload)
                async for token in response:
                    chunks.append(str(token))
            return "".join(chunks)

        raw = asyncio.run(_run_sdk())
        return _extract_json_block(raw)

    agy_bin = _find_cli("agy")
    if not agy_bin:
        raise RuntimeError("Antigravity SDK / agy CLI not installed")
    full_prompt = f"{DIRECTOR_SYSTEM_PROMPT}\n\n{prompt_payload}"
    proc = subprocess.run(
        [agy_bin, "--prompt", full_prompt],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"agy CLI failed: {proc.stderr[:300]}")
    return _extract_json_block(proc.stdout)


def _call_claude_cli(prompt_payload: str) -> dict[str, Any]:
    claude_bin = _find_cli("claude")
    if not claude_bin:
        raise RuntimeError("Claude Code CLI not found")
    full_prompt = f"{DIRECTOR_SYSTEM_PROMPT}\n\n{prompt_payload}"
    proc = subprocess.run(
        [claude_bin, "-p", full_prompt, "--output-format", "text"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Claude CLI failed: {proc.stderr[:300]}")
    return _extract_json_block(proc.stdout)


def _call_codex_cli(prompt_payload: str) -> dict[str, Any]:
    codex_bin = _find_cli("codex")
    if not codex_bin:
        raise RuntimeError("Codex CLI not found")
    full_prompt = f"{DIRECTOR_SYSTEM_PROMPT}\n\n{prompt_payload}"
    proc = subprocess.run(
        [codex_bin, "exec", full_prompt],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Codex CLI failed: {proc.stderr[:300]}")
    return _extract_json_block(proc.stdout)


def _call_gemini_api(prompt_payload: str, api_key: str, model: str = "gemini-2.5-flash") -> dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    body = {
        "system_instruction": {"parts": [{"text": DIRECTOR_SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": prompt_payload}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return _extract_json_block(text)


def _call_openai_compat(
    prompt_payload: str,
    url: str,
    api_key: str,
    model: str,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)
    body = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": DIRECTOR_SYSTEM_PROMPT},
            {"role": "user", "content": prompt_payload},
        ],
    }
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = data["choices"][0]["message"]["content"]
    return _extract_json_block(content)


def _call_ollama(prompt_payload: str, base_url: str, model: str) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/chat"
    body = {
        "model": model,
        "stream": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": DIRECTOR_SYSTEM_PROMPT},
            {"role": "user", "content": prompt_payload},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return _extract_json_block(data["message"]["content"])


# ── Built-in Offline Smart Director (Deterministic NLP) ─────────────────────


def _target_clips_for_scope(project: Project, scope: dict[str, Any], prompt_lower: str) -> list[TimelineClip]:
    v1 = [c for c in project.timeline.clips if c.track == "V1"]
    if not v1:
        return []

    # Explicit beat number mentioned in prompt, e.g. "beat 3" or "line 2"
    m_beat = re.search(r"\b(?:beat|line|clip|shot)\s*#?(\d+)\b", prompt_lower)
    if m_beat:
        idx = int(m_beat.group(1))
        beat = next((b for b in project.beats if b.index == idx), None)
        if beat:
            matches = [c for c in v1 if c.beat_id == beat.id]
            if matches:
                return matches

    # Explicit clip_id from UI selection
    if scope.get("clip_id"):
        found = [c for c in v1 if c.id == scope["clip_id"]]
        if found:
            return found

    # Explicit beat_id from UI selection
    if scope.get("beat_id"):
        found = [c for c in v1 if c.beat_id == scope["beat_id"]]
        if found:
            return found

    # In/Out timeline range
    in_sec = scope.get("in_sec")
    out_sec = scope.get("out_sec")
    if in_sec is not None and out_sec is not None and float(out_sec) > float(in_sec):
        lo, hi = float(in_sec), float(out_sec)
        found = [c for c in v1 if c.timeline_end > lo and c.timeline_start < hi]
        if found:
            return found

    # Speaker name mentioned in prompt
    for a in project.assets:
        if a.speaker and a.speaker.lower() in prompt_lower:
            found = [c for c in v1 if c.speaker.lower() == a.speaker.lower()]
            if found:
                return found

    # Current playhead clip if user says "this bit" / "here" / "this clip" / "this shot"
    if any(k in prompt_lower for k in ("this bit", "this clip", "this shot", "this part", "this line", "here", "current")):
        t = float(scope.get("playhead_sec", 0.0))
        found = [c for c in v1 if c.timeline_start <= t <= c.timeline_end]
        if found:
            return found

    return v1


def _local_smart_director(project: Project, prompt: str, scope: dict[str, Any]) -> dict[str, Any]:
    """Rich offline NLP director so users can direct edits immediately without API keys."""
    p = prompt.lower().strip()
    ops: list[dict[str, Any]] = []
    notes: list[str] = []
    targets = _target_clips_for_scope(project, scope, p)
    by_id = {a.id: a for a in project.assets}

    # 1. Swap take ("swap take", "other take", "take 2", "better take", "alt take", "don't like this take")
    if any(k in p for k in ("take", "swap", "alternate", "alt ", "different delivery", "redo this line", "don't like this bit", "dont like this bit", "fix this bit")):
        explicit_num = re.search(r"take\s*#?(\d+)", p)
        swapped = False
        for clip in targets:
            if not clip.beat_id:
                continue
            beat = next((b for b in project.beats if b.id == clip.beat_id), None)
            if not beat or len(beat.takes) < 2:
                continue
            if explicit_num:
                wanted = int(explicit_num.group(1))
                cand = next((t for t in beat.takes if t.take_number == wanted), None)
            else:
                # Cycle to the next alternate take
                cur_idx = next((i for i, t in enumerate(beat.takes) if t.id == beat.selected_take_id), 0)
                cand = beat.takes[(cur_idx + 1) % len(beat.takes)]
            if cand and cand.id != beat.selected_take_id:
                ops.append({"op": "swap_take", "beat_id": beat.id, "take_id": cand.id})
                notes.append(f"Swapped Beat #{beat.index} to {cand.label} (score {cand.score:.0f}%)")
                swapped = True
                break
        if swapped and len(p.split()) <= 10:
            return {"summary": "; ".join(notes) + ".", "operations": ops}

    # 2. Switch camera angle ("wide", "cam b", "b-cam", "other camera", "switch angle", "other angle")
    if any(k in p for k in ("wide", "cam b", "b-cam", "b cam", "cam a", "a-cam", "angle", "other camera", "switch cam")):
        for clip in targets:
            if len(clip.camera_options) >= 2:
                want_wide = any(k in p for k in ("wide", "cam b", "b-cam", "b cam"))
                want_a = any(k in p for k in ("cam a", "a-cam", "a cam", "tight", "main cam"))
                chosen = None
                for cid in clip.camera_options:
                    if cid == clip.asset_id:
                        continue
                    a = by_id.get(cid)
                    if not a:
                        continue
                    role_l = f"{a.role} {a.filename}".lower()
                    if want_wide and any(w in role_l for w in ("b-cam", "wide", "side", "camb")):
                        chosen = cid
                        break
                    if want_a and any(w in role_l for w in ("a-cam", "main", "cama")):
                        chosen = cid
                        break
                if not chosen:
                    chosen = next((cid for cid in clip.camera_options if cid != clip.asset_id), None)
                if chosen:
                    ops.append({"op": "switch_camera", "clip_id": clip.id, "asset_id": chosen})
                    notes.append(f"Switched {clip.label} to {by_id[chosen].role}")

    # 3. Punch-in / Zoom / Framing
    m_zoom = re.search(r"(?:punch\s*in|zoom\s*in|zoom)\s*(?:by\s*)?(\d{1,2})\s*%", p)
    if m_zoom or any(k in p for k in ("punch in", "zoom in", "closer", "tighter shot", "reset zoom", "zoom out")):
        if any(k in p for k in ("reset zoom", "zoom out")):
            new_zoom = 1.0
        else:
            pct = int(m_zoom.group(1)) if m_zoom else 15
            new_zoom = round(1.0 + max(5, min(60, pct)) / 100.0, 2)
        for clip in targets[:3]:
            ops.append({"op": "set_framing", "clip_id": clip.id, "framing": clip.framing, "zoom": new_zoom, "pan_x": 0.0, "pan_y": -0.05})
        notes.append(f"Set punch-in zoom to {round(new_zoom * 100)}% on {min(3, len(targets))} clip(s)")

    # 4. Split-screen / Side-by-side / Single layout
    if any(k in p for k in ("split screen", "split-screen", "side by side", "side-by-side", "both on screen", "pip", "picture in picture")):
        layout = "pip" if "pip" in p or "picture in picture" in p else ("split_v" if project.settings.aspect_ratio in ("9:16", "4:5") else "split_h")
        for clip in targets[:2]:
            other_video = next(
                (a for a in project.assets if a.kind == "video" and a.id != clip.asset_id and a.speaker.lower() != clip.speaker.lower()),
                None,
            )
            if other_video:
                ops.append({"op": "set_layout", "clip_id": clip.id, "layout": layout, "secondary_asset_id": other_video.id})
                notes.append(f"Enabled {layout.replace('_', ' ')} layout with {other_video.speaker or other_video.filename}")
    elif "single screen" in p or "full screen" in p:
        for clip in targets[:2]:
            ops.append({"op": "set_layout", "clip_id": clip.id, "layout": "single", "secondary_asset_id": None})
            notes.append("Returned clip to full-frame single layout")

    # 5. Pacing & Trimming ("faster", "punchier", "snappy", "slower", "cinematic", "tighten", "trim pause")
    if any(k in p for k in ("snappier", "snappy", "punchier", "faster", "tighten pacing", "more energetic")):
        ops.append({"op": "set_pacing", "pacing": "snappy", "j_cut_ms": 150, "l_cut_ms": 110})
        notes.append("Set pacing to Snappy with tighter pause trims and 150ms J-cuts")
    elif any(k in p for k in ("cinematic", "slower", "breathe", "more room")):
        ops.append({"op": "set_pacing", "pacing": "cinematic", "j_cut_ms": 180, "l_cut_ms": 200})
        notes.append("Set pacing to Cinematic with breathing room and smooth L-cuts")
    elif "conversational" in p or "natural pace" in p:
        ops.append({"op": "set_pacing", "pacing": "conversational", "j_cut_ms": 120, "l_cut_ms": 100})
        notes.append("Set pacing to Conversational")

    if any(k in p for k in ("trim", "shorter", "cut pause", "awkward pause", "tighten this")):
        for clip in targets[:2]:
            ops.append({"op": "trim_clip", "clip_id": clip.id, "start_delta": 0.18, "end_delta": -0.22})
        notes.append("Tightened head/tail dead air on selected clip(s)")

    # 6. Delete / cut out beat or clip
    if any(k in p for k in ("delete", "remove this", "drop beat", "drop line", "cut this bit", "cut line", "skip beat")):
        if targets and len(targets) <= 2:
            for clip in targets:
                ops.append({"op": "delete_clip", "clip_id": clip.id})
            notes.append(f"Removed {len(targets)} clip(s) and closed the timeline gap")

    # 7. Color Look changes
    look_aliases = {
        "warm": "film_warm",
        "kodak": "film_warm",
        "crisp": "studio_crisp",
        "studio": "studio_crisp",
        "cool": "cool_slate",
        "slate": "cool_slate",
        "16mm": "vintage_16mm",
        "vintage": "vintage_16mm",
        "film": "vintage_16mm",
        "vivid": "vivid_social",
        "social": "vivid_social",
        "mono": "editorial_mono",
        "black and white": "editorial_mono",
        "b&w": "editorial_mono",
        "natural": "natural",
    }
    if any(k in p for k in ("look", "grade", "color", "colour", "black and white", "b&w", "kodak", "16mm", "vintage", "warm", "mono", "vivid")):
        for kw, look_id in look_aliases.items():
            if kw in p:
                scope_clip_id = targets[0].id if (len(targets) == 1 and "all" not in p and "whole" not in p) else None
                ops.append({"op": "set_look", "clip_id": scope_clip_id, "look": look_id})
                notes.append(f"Applied {LOOKS[look_id].name} look")
                break

    # 8. Audio / Music volume
    if any(k in p for k in ("music", "volume", "louder", "quieter", "lower", "boost", "duck", "mute")):
        if "music" in p:
            if any(k in p for k in ("mute", "off", "remove music", "no music")):
                ops.append({"op": "set_audio", "clip_id": None, "music_volume_db": -60.0, "music_duck_db": -12.0})
                notes.append("Muted the background music bed")
            elif any(k in p for k in ("lower", "drop", "quieter", "down", "softer")):
                new_vol = max(-36.0, project.settings.music_volume_db - 6.0)
                ops.append({"op": "set_audio", "clip_id": None, "music_volume_db": new_vol, "music_duck_db": -14.0})
                notes.append(f"Lowered music bed to {new_vol:.0f} dB with stronger vocal ducking")
            elif any(k in p for k in ("louder", "up", "boost", "higher")):
                new_vol = min(-6.0, project.settings.music_volume_db + 5.0)
                ops.append({"op": "set_audio", "clip_id": None, "music_volume_db": new_vol})
                notes.append(f"Raised music bed to {new_vol:.0f} dB")
        elif targets:
            delta = 3.0 if any(k in p for k in ("boost", "louder", "up")) else -3.0
            for clip in targets[:2]:
                ops.append({"op": "set_audio", "clip_id": clip.id, "gain_db": round(clip.gain_db + delta, 1)})
            notes.append(f"Adjusted dialogue gain by {delta:+.1f} dB on selected clip(s)")

    # 9. Aspect Ratio
    for ratio in ("9:16", "16:9", "4:5", "1:1"):
        if ratio in p:
            ops.append({"op": "set_aspect", "aspect_ratio": ratio})
            notes.append(f"Switched project framing to {ratio}")
            break
    if "youtube" in p and not any(o["op"] == "set_aspect" for o in ops):
        ops.append({"op": "set_aspect", "aspect_ratio": "16:9"})
        notes.append("Switched project framing to 16:9 YouTube")
    elif any(k in p for k in ("reel", "tiktok", "shorts", "vertical")) and not any(o["op"] == "set_aspect" for o in ops):
        ops.append({"op": "set_aspect", "aspect_ratio": "9:16"})
        notes.append("Switched project framing to 9:16 vertical")

    # 10. Captions / Title cards
    if any(k in p for k in ("caption", "subtitle", "title")):
        m_quote = re.search(r'["\']([^"\']{2,60})["\']', prompt)
        if any(k in p for k in ("off", "hide", "disable", "no caption")):
            ops.append({"op": "update_caption", "beat_id": None, "caption_style": "off"})
            notes.append("Turned captions off")
        elif "bold" in p or "reels" in p:
            ops.append({"op": "update_caption", "beat_id": None, "caption_style": "reels_bold"})
            notes.append("Switched captions to Bold Reels style")
        elif "kinetic" in p or "pop" in p:
            ops.append({"op": "update_caption", "beat_id": None, "caption_style": "kinetic"})
            notes.append("Switched captions to Kinetic Pop style")
        elif "minimal" in p:
            ops.append({"op": "update_caption", "beat_id": None, "caption_style": "minimal"})
            notes.append("Switched captions to Minimal lower-third style")
        if m_quote and targets and targets[0].beat_id:
            ops.append({"op": "update_caption", "beat_id": targets[0].beat_id, "on_screen_text": m_quote.group(1)})
            notes.append(f'Updated on-screen title to "{m_quote.group(1)}"')

    # 11. Transitions
    if any(k in p for k in ("transition", "crossfade", "fade", "dip to black", "whip")):
        kind = "whip" if "whip" in p else ("dip_black" if "dip" in p or "black" in p else "crossfade")
        for clip in targets[:2]:
            ops.append({"op": "set_transition", "clip_id": clip.id, "transition_in": kind, "duration": 0.25})
        notes.append(f"Added {kind.replace('_', ' ')} transition on selected clip(s)")

    if not ops:
        # Helpful fallback: if scoped to a beat with alternates, swap take; otherwise tighten pacing
        if targets and targets[0].beat_id:
            beat = next((b for b in project.beats if b.id == targets[0].beat_id), None)
            if beat and len(beat.takes) >= 2:
                cur_idx = next((i for i, t in enumerate(beat.takes) if t.id == beat.selected_take_id), 0)
                alt = beat.takes[(cur_idx + 1) % len(beat.takes)]
                ops.append({"op": "swap_take", "beat_id": beat.id, "take_id": alt.id})
                notes.append(f"Swapped Beat #{beat.index} to alternate {alt.label}")
        if not ops:
            return {
                "summary": (
                    "I didn't match a specific automated edit from that note in offline mode. "
                    "Try instructions like 'swap take on beat 2', 'cut to wide camera', 'punch in 15%', "
                    "'make this split screen', 'lower music', 'Kodak Warm look', or connect Antigravity / Claude / Gemini in Settings."
                ),
                "operations": [],
            }

    return {"summary": " · ".join(notes) + ".", "operations": ops}


# ── Operation Executor ──────────────────────────────────────────────────────


def apply_director_operations(project: Project, operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministically apply validated edit operations to the project, returning applied diffs."""
    applied: list[dict[str, Any]] = []
    by_id = {a.id: a for a in project.assets}
    need_reassemble = False
    need_reflow = False

    for op_item in operations:
        op = str(op_item.get("op", "")).strip()

        if op == "swap_take":
            beat = next((b for b in project.beats if b.id == op_item.get("beat_id")), None)
            take_id = op_item.get("take_id")
            if beat and any(t.id == take_id for t in beat.takes):
                old_id = beat.selected_take_id
                beat.selected_take_id = take_id
                new_take = next(t for t in beat.takes if t.id == take_id)
                need_reassemble = True
                applied.append({"op": op, "detail": f"Beat #{beat.index} → {new_take.label}", "before": old_id, "after": take_id})

        elif op == "switch_camera":
            clip = next((c for c in project.timeline.clips if c.id == op_item.get("clip_id")), None)
            new_asset = by_id.get(str(op_item.get("asset_id", "")))
            if clip and new_asset and new_asset.has_video:
                old_asset = by_id.get(clip.asset_id)
                if old_asset and old_asset.sync_group_id and old_asset.sync_group_id == new_asset.sync_group_id:
                    delta = old_asset.sync_offset_sec - new_asset.sync_offset_sec
                    dur = clip.source_end - clip.source_start
                    new_start = max(0.0, min(max(0.0, new_asset.duration - dur), round(clip.source_start + delta, 3)))
                    clip.source_start = new_start
                    clip.source_end = round(min(new_asset.duration, new_start + dur), 3)
                clip.asset_id = new_asset.id
                clip.label = re.sub(r"·\s*[^·]+$", f"· {new_asset.role}", clip.label) if "·" in clip.label else new_asset.role
                if clip.audio_asset_id and clip.audio_asset_id in by_id:
                    aud = by_id[clip.audio_asset_id]
                    clip.audio_offset_sec = round(new_asset.sync_offset_sec - aud.sync_offset_sec, 4)
                applied.append({"op": op, "detail": f"Camera → {new_asset.role} ({new_asset.filename})"})

        elif op == "trim_clip":
            clip = next((c for c in project.timeline.clips if c.id == op_item.get("clip_id")), None)
            if clip:
                asset = by_id.get(clip.asset_id)
                max_end = asset.duration if asset else clip.source_end + 10.0
                s_delta = float(op_item.get("start_delta", 0.0))
                e_delta = float(op_item.get("end_delta", 0.0))
                new_s = max(0.0, round(clip.source_start + s_delta, 3))
                new_e = min(max_end, round(clip.source_end + e_delta, 3))
                if new_e - new_s >= 0.35:
                    clip.source_start = new_s
                    clip.source_end = new_e
                    need_reflow = True
                    applied.append({"op": op, "detail": f"Trimmed {clip.label} ({s_delta:+.2f}s / {e_delta:+.2f}s)"})

        elif op == "delete_clip":
            cid = op_item.get("clip_id")
            clip = next((c for c in project.timeline.clips if c.id == cid), None)
            if clip:
                project.timeline.clips = [c for c in project.timeline.clips if c.id != cid]
                project.timeline.captions = [cap for cap in project.timeline.captions if cap.clip_id != cid]
                need_reflow = True
                applied.append({"op": op, "detail": f"Removed {clip.label}"})

        elif op == "split_clip":
            clip = next((c for c in project.timeline.clips if c.id == op_item.get("clip_id")), None)
            at_sec = float(op_item.get("at_timeline_sec", 0.0))
            if clip and clip.timeline_start + 0.35 < at_sec < clip.timeline_end - 0.35:
                offset = round(at_sec - clip.timeline_start, 3)
                right = clip.model_copy(deep=True)
                from cutroom.models import new_id

                right.id = new_id("clip")
                right.source_start = round(clip.source_start + offset, 3)
                right.timeline_start = round(at_sec, 3)
                clip.source_end = round(clip.source_start + offset, 3)
                clip.timeline_end = round(at_sec, 3)
                sec_cam = op_item.get("second_camera_asset_id")
                if sec_cam and sec_cam in by_id:
                    right.asset_id = sec_cam
                project.timeline.clips.append(right)
                need_reflow = True
                applied.append({"op": op, "detail": f"Split {clip.label} at {at_sec:.2f}s"})

        elif op == "set_framing":
            clip = next((c for c in project.timeline.clips if c.id == op_item.get("clip_id")), None)
            if clip:
                if op_item.get("framing") in ("crop", "smart_fit", "bars"):
                    clip.framing = op_item["framing"]
                if op_item.get("zoom") is not None:
                    clip.zoom = max(1.0, min(2.2, round(float(op_item["zoom"]), 2)))
                if op_item.get("pan_x") is not None:
                    clip.pan_x = max(-1.0, min(1.0, round(float(op_item["pan_x"]), 2)))
                if op_item.get("pan_y") is not None:
                    clip.pan_y = max(-1.0, min(1.0, round(float(op_item["pan_y"]), 2)))
                applied.append({"op": op, "detail": f"Framing {clip.framing} · {round(clip.zoom * 100)}% zoom"})

        elif op == "set_layout":
            clip = next((c for c in project.timeline.clips if c.id == op_item.get("clip_id")), None)
            if clip and op_item.get("layout") in ("single", "split_v", "split_h", "pip"):
                clip.layout = op_item["layout"]
                sec = op_item.get("secondary_asset_id")
                clip.secondary_asset_id = sec if (sec and sec in by_id) else None
                applied.append({"op": op, "detail": f"Layout → {clip.layout} on {clip.label}"})

        elif op == "set_look":
            look = str(op_item.get("look", "natural"))
            if look in LOOKS:
                cid = op_item.get("clip_id")
                if cid:
                    clip = next((c for c in project.timeline.clips if c.id == cid), None)
                    if clip:
                        clip.look = look
                else:
                    project.settings.look = look
                    for c in project.timeline.clips:
                        if c.track in ("V1", "V2"):
                            c.look = look
                applied.append({"op": op, "detail": f"Look → {LOOKS[look].name}"})

        elif op == "set_audio":
            cid = op_item.get("clip_id")
            if cid:
                clip = next((c for c in project.timeline.clips if c.id == cid), None)
                if clip and op_item.get("gain_db") is not None:
                    clip.gain_db = max(-40.0, min(18.0, round(float(op_item["gain_db"]), 1)))
                    applied.append({"op": op, "detail": f"Audio gain {clip.gain_db:+.1f} dB on {clip.label}"})
            if op_item.get("music_volume_db") is not None:
                val = max(-60.0, min(0.0, round(float(op_item["music_volume_db"]), 1)))
                project.settings.music_volume_db = val
                for c in project.timeline.clips:
                    if c.track == "A2":
                        c.gain_db = val
                applied.append({"op": op, "detail": f"Music bed → {val:.0f} dB"})
            if op_item.get("music_duck_db") is not None:
                project.settings.music_duck_db = max(-24.0, min(0.0, round(float(op_item["music_duck_db"]), 1)))

        elif op == "set_pacing":
            pacing = op_item.get("pacing")
            if pacing in ("snappy", "conversational", "cinematic"):
                project.settings.pacing = pacing
            if op_item.get("j_cut_ms") is not None:
                project.settings.j_cut_ms = max(0, min(600, int(op_item["j_cut_ms"])))
            if op_item.get("l_cut_ms") is not None:
                project.settings.l_cut_ms = max(0, min(600, int(op_item["l_cut_ms"])))
            need_reassemble = True
            applied.append({"op": op, "detail": f"Pacing → {project.settings.pacing} (J {project.settings.j_cut_ms}ms / L {project.settings.l_cut_ms}ms)"})

        elif op == "set_aspect":
            ratio = op_item.get("aspect_ratio")
            if ratio in ("9:16", "16:9", "4:5", "1:1"):
                project.settings.aspect_ratio = ratio
                applied.append({"op": op, "detail": f"Aspect ratio → {ratio}"})

        elif op == "update_caption":
            style = op_item.get("caption_style")
            if style in ("editorial", "reels_bold", "minimal", "kinetic", "off"):
                project.settings.caption_style = style
                project.settings.captions_enabled = style != "off"
                for cap in project.timeline.captions:
                    cap.style = style
                applied.append({"op": op, "detail": f"Captions → {style}"})
            bid = op_item.get("beat_id")
            if bid:
                beat = next((b for b in project.beats if b.id == bid), None)
                if beat:
                    if op_item.get("on_screen_text") is not None:
                        beat.on_screen_text = str(op_item["on_screen_text"])
                        need_reassemble = True
                        applied.append({"op": op, "detail": f'Title card → "{beat.on_screen_text}"'})
                    if op_item.get("caption_text") is not None:
                        beat.text = str(op_item["caption_text"])
                        need_reassemble = True

        elif op == "set_transition":
            clip = next((c for c in project.timeline.clips if c.id == op_item.get("clip_id")), None)
            kind = op_item.get("transition_in")
            if clip and kind in ("cut", "crossfade", "dip_black", "whip"):
                clip.transition_in = kind
                clip.transition_duration = max(0.1, min(1.0, float(op_item.get("duration", 0.25))))
                applied.append({"op": op, "detail": f"Transition → {kind} ({clip.transition_duration:.2f}s)"})

    if need_reassemble:
        project.timeline = assemble_timeline(project)
    elif need_reflow:
        reflow_v1_timeline(project)

    return applied


def run_director(
    project: Project,
    prompt: str,
    scope: dict[str, Any] | None = None,
    provider: str = "auto",
    app_settings: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """Execute a natural-language revision note and return (summary, applied_ops, provider_used)."""
    scope = scope or {}
    settings = app_settings or {}
    providers = {p["id"]: p for p in detect_providers(settings)}

    chosen = provider if provider and provider != "auto" else "auto"
    if chosen == "auto":
        for candidate in ("antigravity", "claude", "codex", "gemini", "openrouter", "openai", "ollama", "local"):
            if providers.get(candidate, {}).get("available"):
                chosen = candidate
                break

    context_json = json.dumps(
        {"request": prompt, "project": _build_project_context(project, scope)},
        ensure_ascii=False,
    )

    plan: dict[str, Any]
    used_provider = chosen
    try:
        if chosen == "antigravity":
            plan = _call_antigravity(context_json)
        elif chosen == "claude":
            plan = _call_claude_cli(context_json)
        elif chosen == "codex":
            plan = _call_codex_cli(context_json)
        elif chosen == "gemini":
            key = str(settings.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY", ""))
            plan = _call_gemini_api(context_json, key, str(settings.get("gemini_model") or "gemini-2.5-flash"))
        elif chosen == "openrouter":
            key = str(settings.get("openrouter_api_key") or os.environ.get("OPENROUTER_API_KEY", ""))
            plan = _call_openai_compat(
                context_json,
                "https://openrouter.ai/api/v1/chat/completions",
                key,
                str(settings.get("openrouter_model") or "google/gemini-2.5-flash"),
                {"HTTP-Referer": "https://cutroom.local", "X-Title": "Cutroom"},
            )
        elif chosen == "openai":
            key = str(settings.get("openai_api_key") or os.environ.get("OPENAI_API_KEY", ""))
            plan = _call_openai_compat(
                context_json,
                "https://api.openai.com/v1/chat/completions",
                key,
                str(settings.get("openai_model") or "gpt-4o-mini"),
            )
        elif chosen == "ollama":
            plan = _call_ollama(
                context_json,
                str(settings.get("ollama_url") or "http://localhost:11434"),
                str(settings.get("ollama_model") or "llama3.2"),
            )
        else:
            plan = _local_smart_director(project, prompt, scope)
            used_provider = "local"
    except Exception as exc:
        # Seamless fallback to Built-in Local Smart Director so the editor never stalls
        plan = _local_smart_director(project, prompt, scope)
        plan["summary"] = f"{plan.get('summary', '')} (Fallback from {chosen}: {str(exc)[:80]})".strip()
        used_provider = "local"

    ops = plan.get("operations") if isinstance(plan.get("operations"), list) else []
    applied = apply_director_operations(project, ops)
    summary = str(plan.get("summary") or ("Applied changes." if applied else "No timeline changes required."))
    return summary, applied, used_provider
