#!/usr/bin/env python3
"""Cutroom Web & Desktop API Server (FastAPI + Uvicorn).

Serves the Cutroom Studio SPA, HTTP Range-capable media streaming, project persistence,
FFmpeg media probing, cross-correlation sync, take matching, AI Director (Antigravity /
Claude / Codex / Gemini / OpenRouter / OpenAI / Ollama / Local), and background exports.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
from typing import Any
import webbrowser

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from cutroom import __version__
from cutroom.assembler import assemble_timeline, reflow_v1_timeline
from cutroom.demo import create_trades_demo_project
from cutroom.director import detect_providers, run_director
from cutroom.looks import LOOKS, list_looks
from cutroom.matcher import match_takes_to_beats
from cutroom.models import (
    DirectorMessage,
    EditSettings,
    ExportRecord,
    ExportRequest,
    Project,
    new_id,
)
from cutroom.probe import AUDIO_EXTS, VIDEO_EXTS, probe_asset
from cutroom.proxy import has_proxy, proxy_path_for, schedule_proxy_for_asset
from cutroom.renderer import detect_video_encoder, render_project
from cutroom.script_parser import parse_script
from cutroom.storage import StudioStorage
from cutroom.sync import cluster_and_sync_assets
from cutroom.transcribe import detect_transcription_backends, transcribe_asset

ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"

storage = StudioStorage()
executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cutroom-worker")
_export_lock = threading.Lock()
_active_exports: dict[str, ExportRecord] = {}
_login_failures: dict[str, list[float]] = {}
_auth_lock = threading.Lock()

SESSION_COOKIE = "cutroom_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30  # 30 days


def _configured_password() -> str:
    return os.environ.get("CUTROOM_PASSWORD", "").strip()


def _session_secret() -> bytes:
    key_file = storage.state_dir / "session.key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32), encoding="utf-8")
    raw_key = key_file.read_text(encoding="utf-8").strip()
    # Mix the active password into the signing key so changing CUTROOM_PASSWORD signs everyone out
    return hashlib.sha256(f"{raw_key}:{_configured_password()}".encode("utf-8")).digest()


def _make_session_token() -> str:
    exp = int(time.time()) + SESSION_MAX_AGE
    payload = f"cutroom:{exp}"
    sig = hmac.new(_session_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _verify_session_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    exp_s, sig = token.split(".", 1)
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expected = hmac.new(_session_secret(), f"cutroom:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _default_media_dir() -> Path:
    env_dir = os.environ.get("CUTROOM_MEDIA_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser()
        if p.exists() and p.is_dir():
            return p
    return Path.home()


app = FastAPI(title="Cutroom Studio API", version=__version__)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def password_auth_middleware(request: Request, call_next):
    pw = _configured_password()
    if not pw:
        return await call_next(request)

    path = request.url.path
    # Always keep healthcheck, login endpoints, and stylesheets open
    if path in ("/api/health", "/login", "/api/login", "/api/logout") or path.startswith("/css/"):
        return await call_next(request)

    token = request.cookies.get(SESSION_COOKIE)
    if _verify_session_token(token):
        return await call_next(request)

    if path.startswith("/api/"):
        return JSONResponse({"detail": "Authentication required"}, status_code=401)
    return RedirectResponse(url="/login", status_code=302)


class LoginBody(BaseModel):
    password: str


@app.get("/login", response_class=HTMLResponse)
def serve_login() -> Response:
    if not _configured_password():
        return RedirectResponse(url="/", status_code=302)
    login_path = WEB_DIR / "login.html"
    if not login_path.exists():
        return HTMLResponse("<h1>Login UI missing</h1>", status_code=500)
    return FileResponse(str(login_path), media_type="text/html")


@app.post("/api/login")
def api_login(body: LoginBody, request: Request) -> Response:
    expected = _configured_password()
    if not expected:
        return JSONResponse({"ok": True})

    ip = request.client.host if request.client else "unknown"
    now = time.time()
    with _auth_lock:
        recent = [ts for ts in _login_failures.get(ip, []) if now - ts < 60.0]
        if len(recent) >= 5:
            _login_failures[ip] = recent
            raise HTTPException(status_code=429, detail="Too many failed attempts. Wait 60 seconds and try again.")

        if not hmac.compare_digest(body.password.strip(), expected):
            recent.append(now)
            _login_failures[ip] = recent
            raise HTTPException(status_code=401, detail="Incorrect studio password.")

        _login_failures.pop(ip, None)

    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        key=SESSION_COOKIE,
        value=_make_session_token(),
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return resp


@app.post("/api/logout")
def api_logout() -> Response:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(key=SESSION_COOKIE, path="/")
    return resp


# ── Request Schemas ─────────────────────────────────────────────────────────


class CreateProjectBody(BaseModel):
    name: str = "Untitled Cut"
    description: str = ""
    raw_script: str = ""
    aspect_ratio: str = "9:16"


class UpdateScriptBody(BaseModel):
    raw_script: str
    auto_match: bool = True


class ImportLocalBody(BaseModel):
    paths: list[str]
    speaker: str | None = None
    location: str | None = None
    role: str | None = None
    kind: str | None = None


class UpdateAssetBody(BaseModel):
    kind: str | None = None
    role: str | None = None
    speaker: str | None = None
    location: str | None = None
    transcript: str | None = None
    notes: str | None = None


class UpdateSyncGroupBody(BaseModel):
    audio_master_id: str | None = None
    member_offsets: dict[str, float] | None = None


class UpdateBeatBody(BaseModel):
    selected_take_id: str | None = None
    included: bool | None = None
    text: str | None = None
    on_screen_text: str | None = None
    broll_cue: str | None = None
    speaker: str | None = None
    reassemble: bool = True


class UpdateClipBody(BaseModel):
    asset_id: str | None = None
    secondary_asset_id: str | None = None
    audio_asset_id: str | None = None
    source_start: float | None = None
    source_end: float | None = None
    timeline_start: float | None = None
    timeline_end: float | None = None
    framing: str | None = None
    layout: str | None = None
    zoom: float | None = None
    pan_x: float | None = None
    pan_y: float | None = None
    look: str | None = None
    gain_db: float | None = None
    muted: bool | None = None
    j_cut_sec: float | None = None
    l_cut_sec: float | None = None
    transition_in: str | None = None
    transition_duration: float | None = None
    caption_text: str | None = None
    on_screen_text: str | None = None


class SplitClipBody(BaseModel):
    at_timeline_sec: float
    second_camera_asset_id: str | None = None


class DirectorBody(BaseModel):
    prompt: str
    provider: str = "auto"
    scope: dict[str, Any] = Field(default_factory=dict)


class SettingsPatchBody(BaseModel):
    ai_provider: str | None = None
    antigravity_model: str | None = None
    openrouter_model: str | None = None
    gemini_model: str | None = None
    openai_model: str | None = None
    ollama_url: str | None = None
    ollama_model: str | None = None
    whisper_model: str | None = None
    openrouter_api_key: str | None = None
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    theme: str | None = None


# ── Helpers ─────────────────────────────────────────────────────────────────


def _require_project(project_id: str) -> Project:
    proj = storage.load_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return proj


def _range_file_response(file_path: Path, request: Request) -> Response:
    """Serve local video/audio with HTTP 206 Byte Range support for instant HTML5 scrubbing."""
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Media file not found")

    file_size = file_path.stat().st_size
    content_type, _ = mimetypes.guess_type(str(file_path))
    content_type = content_type or "application/octet-stream"
    range_header = request.headers.get("range")

    if not range_header:
        return FileResponse(
            str(file_path),
            media_type=content_type,
            headers={"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"},
        )

    m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
    if not m:
        raise HTTPException(status_code=416, detail="Invalid Range header")

    start_s, end_s = m.group(1), m.group(2)
    start = int(start_s) if start_s else 0
    end = int(end_s) if end_s else min(file_size - 1, start + 8 * 1024 * 1024 - 1)
    if start >= file_size:
        raise HTTPException(status_code=416, detail="Range not satisfiable")
    end = min(end, file_size - 1)
    length = end - start + 1

    def iter_bytes():
        with file_path.open("rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(262144, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Cache-Control": "private, max-age=3600",
    }
    return StreamingResponse(iter_bytes(), status_code=206, media_type=content_type, headers=headers)


def _safe_settings_view(raw: dict[str, Any]) -> dict[str, Any]:
    out = dict(raw)
    for k in ("openrouter_api_key", "gemini_api_key", "openai_api_key"):
        val = str(out.get(k) or "")
        out[f"{k}_set"] = bool(val)
        out[k] = ("••••" + val[-4:]) if len(val) > 6 else ("••••" if val else "")
    return out


# ── System & Health Endpoints ───────────────────────────────────────────────


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "app": "Cutroom", "version": __version__}


@app.get("/api/system")
def system_info() -> dict[str, Any]:
    from cutroom.hardware import detect_gpu_capabilities

    app_settings = storage.load_app_settings()
    gpu = detect_gpu_capabilities()
    return {
        "app": "Cutroom",
        "version": __version__,
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "video_encoder": gpu["h264_encoder"],
        "gpu": gpu,
        "providers": detect_providers(app_settings),
        "transcription_backends": detect_transcription_backends(app_settings),
        "looks": list_looks(),
        "media_dir": str(_default_media_dir()),
        "state_dir": str(storage.state_dir),
        "exports_dir": str(storage.exports_dir),
        "auth_enabled": bool(_configured_password()),
        "server_mode": os.environ.get("CUTROOM_SERVER_MODE", "").lower() in ("1", "true", "yes"),
    }


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    raw = storage.load_app_settings()
    return {"settings": _safe_settings_view(raw), "providers": detect_providers(raw)}


@app.patch("/api/settings")
def patch_settings(body: SettingsPatchBody) -> dict[str, Any]:
    updates = body.model_dump(exclude_none=True)
    # Don't overwrite saved API keys with masked placeholder strings
    for k in ("openrouter_api_key", "gemini_api_key", "openai_api_key"):
        if k in updates and str(updates[k]).startswith("••••"):
            updates.pop(k)
    saved = storage.save_app_settings(updates)
    return {"settings": _safe_settings_view(saved), "providers": detect_providers(saved)}


@app.get("/api/fs/browse")
def browse_local_fs(path: str = "") -> dict[str, Any]:
    """Browse mapped footage directory (CUTROOM_MEDIA_DIR) or local folders for zero-copy media import."""
    default_dir = _default_media_dir()
    target = Path(path).expanduser() if path else default_dir
    if not target.exists() or not target.is_dir():
        target = default_dir
    entries: list[dict[str, Any]] = []
    media_exts = VIDEO_EXTS | AUDIO_EXTS
    try:
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name.startswith("."):
                continue
            if child.is_dir():
                entries.append({"name": child.name, "path": str(child), "is_dir": True, "size": 0})
            elif child.suffix.lower() in media_exts:
                entries.append(
                    {
                        "name": child.name,
                        "path": str(child),
                        "is_dir": False,
                        "size": child.stat().st_size,
                        "ext": child.suffix.lower(),
                    }
                )
    except PermissionError:
        pass
    parent = str(target.parent) if target.parent != target else ""
    return {"current": str(target), "parent": parent, "entries": entries[:200]}


# ── Projects CRUD & Demo ────────────────────────────────────────────────────


@app.get("/api/projects")
def list_projects() -> dict[str, Any]:
    return {"projects": storage.list_projects()}


@app.post("/api/projects")
def create_project(body: CreateProjectBody) -> dict[str, Any]:
    proj = Project(
        name=body.name.strip() or "Untitled Cut",
        description=body.description.strip(),
        raw_script=body.raw_script,
    )
    if body.aspect_ratio in ("9:16", "16:9", "4:5", "1:1"):
        proj.settings.aspect_ratio = body.aspect_ratio  # type: ignore[assignment]
    if proj.raw_script.strip():
        proj.beats = parse_script(proj.raw_script)
    storage.save_project(proj)
    return {"project": proj.model_dump(mode="json")}


@app.post("/api/projects/demo/trades")
def load_trades_demo() -> dict[str, Any]:
    """Create a fresh playable 'Hey, We're TRADES' project with real FFmpeg multi-house media."""
    proj = create_trades_demo_project(storage)
    for asset in proj.assets:
        schedule_proxy_for_asset(asset, storage.cache_dir)
    return {"project": proj.model_dump(mode="json")}


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> dict[str, Any]:
    proj = _require_project(project_id)
    for asset in proj.assets:
        schedule_proxy_for_asset(asset, storage.cache_dir)
    return {"project": proj.model_dump(mode="json")}


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str) -> dict[str, Any]:
    if not storage.delete_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    return {"deleted": project_id}


# ── Media Upload, Import, Streaming & Editing ───────────────────────────────


@app.post("/api/projects/{project_id}/media/upload")
async def upload_media(
    project_id: str,
    files: list[UploadFile] = File(...),
    speaker: str = Form(default=""),
    location: str = Form(default=""),
    role: str = Form(default=""),
    kind: str = Form(default=""),
) -> dict[str, Any]:
    proj = _require_project(project_id)
    upload_dir = storage.project_upload_dir(project_id)
    added: list[dict[str, Any]] = []
    overrides: dict[str, Any] = {}
    if speaker.strip():
        overrides["speaker"] = speaker.strip()
    if location.strip():
        overrides["location"] = location.strip()
    if role.strip():
        overrides["role"] = role.strip()
    if kind.strip() in ("video", "audio", "music", "broll"):
        overrides["kind"] = kind.strip()

    for up in files:
        raw_name = Path(up.filename or f"clip_{secrets.token_hex(4)}.mp4").name
        safe_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", raw_name).strip() or "media.mp4"
        dest = upload_dir / safe_name
        counter = 2
        while dest.exists():
            dest = upload_dir / f"{Path(safe_name).stem} ({counter}){Path(safe_name).suffix}"
            counter += 1

        content = await up.read()
        dest.write_bytes(content)

        try:
            asset = probe_asset(dest, storage.cache_dir, overrides=overrides)
        except Exception as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"Could not analyze {safe_name}: {exc}") from exc

        proj.assets.append(asset)
        schedule_proxy_for_asset(asset, storage.cache_dir)
        added.append(asset.model_dump(mode="json"))

    storage.save_project(proj)
    return {"added": added, "project": proj.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/media/import-local")
def import_local_media(project_id: str, body: ImportLocalBody) -> dict[str, Any]:
    """Reference local files directly without duplicating gigabytes on disk."""
    proj = _require_project(project_id)
    existing_paths = {a.path for a in proj.assets}
    overrides = {
        k: v
        for k, v in {
            "speaker": body.speaker,
            "location": body.location,
            "role": body.role,
            "kind": body.kind,
        }.items()
        if v
    }
    added: list[dict[str, Any]] = []
    media_exts = VIDEO_EXTS | AUDIO_EXTS

    expanded: list[Path] = []
    for raw_p in body.paths:
        p = Path(raw_p).expanduser().resolve()
        if p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and child.suffix.lower() in media_exts:
                    expanded.append(child)
        elif p.is_file() and p.suffix.lower() in media_exts:
            expanded.append(p)

    for fp in expanded:
        if str(fp) in existing_paths:
            continue
        asset = probe_asset(fp, storage.cache_dir, overrides=overrides)
        proj.assets.append(asset)
        schedule_proxy_for_asset(asset, storage.cache_dir)
        existing_paths.add(str(fp))
        added.append(asset.model_dump(mode="json"))

    storage.save_project(proj)
    return {"added": added, "project": proj.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/media/{asset_id}")
def update_media_asset(project_id: str, asset_id: str, body: UpdateAssetBody) -> dict[str, Any]:
    proj = _require_project(project_id)
    asset = next((a for a in proj.assets if a.id == asset_id), None)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    for field, val in body.model_dump(exclude_none=True).items():
        setattr(asset, field, val)
    if body.transcript is not None and asset.speech_segments:
        asset.speech_segments[0].text = body.transcript
    storage.save_project(proj)
    return {"project": proj.model_dump(mode="json")}


@app.delete("/api/projects/{project_id}/media/{asset_id}")
def delete_media_asset(project_id: str, asset_id: str) -> dict[str, Any]:
    proj = _require_project(project_id)
    proj.assets = [a for a in proj.assets if a.id != asset_id]
    proj.timeline.clips = [c for c in proj.timeline.clips if c.asset_id != asset_id]
    reflow_v1_timeline(proj)
    storage.save_project(proj)
    return {"project": proj.model_dump(mode="json")}


@app.get("/api/media/{project_id}/{asset_id}")
def stream_media(project_id: str, asset_id: str, request: Request, proxy: int = 1) -> Response:
    proj = _require_project(project_id)
    asset = next((a for a in proj.assets if a.id == asset_id), None)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    target = Path(asset.path)
    using_proxy = False
    if proxy and asset.has_video and asset.sha256:
        if has_proxy(storage.cache_dir, asset.sha256):
            target = proxy_path_for(storage.cache_dir, asset.sha256)
            using_proxy = True
        else:
            schedule_proxy_for_asset(asset, storage.cache_dir)
    resp = _range_file_response(target, request)
    resp.headers["X-Cutroom-Proxy"] = "1" if using_proxy else "0"
    return resp


@app.get("/api/cache/{filename}")
def get_cache_file(filename: str) -> FileResponse:
    safe = Path(filename).name
    target = storage.cache_dir / safe
    if not target.exists():
        raise HTTPException(status_code=404, detail="Cached preview not found")
    return FileResponse(str(target), headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/exports/{project_id}/{filename}")
def get_export_file(project_id: str, filename: str, request: Request) -> Response:
    safe_proj = "".join(ch for ch in project_id if ch.isalnum() or ch in ("-", "_"))
    safe_name = Path(filename).name
    target = storage.exports_dir / safe_proj / safe_name
    if not target.exists():
        raise HTTPException(status_code=404, detail="Export file not found")
    return _range_file_response(target, request)


# ── Script, Sync, Match & Full Auto-Assemble Pipeline ───────────────────────


@app.put("/api/projects/{project_id}/script")
def update_script(project_id: str, body: UpdateScriptBody) -> dict[str, Any]:
    proj = _require_project(project_id)
    proj.raw_script = body.raw_script
    proj.beats = parse_script(body.raw_script)
    if body.auto_match and proj.assets:
        match_takes_to_beats(proj.beats, proj.assets, proj.sync_groups, proj.settings.prefer_external_audio)
    storage.save_project(proj)
    return {"project": proj.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/assemble")
def run_auto_assemble(project_id: str) -> dict[str, Any]:
    """Run the full Sync → Transcribe → Match Takes → Assemble Timeline pipeline."""
    proj = _require_project(project_id)
    app_settings = storage.load_app_settings()

    # 1. Parse script if raw_script is present and beats are empty
    if proj.raw_script.strip() and not proj.beats:
        proj.beats = parse_script(proj.raw_script)

    # 2. Cluster & sync multi-cam / external mic groups
    proj.sync_groups = cluster_and_sync_assets(proj.assets)

    # 3. Transcribe any un-transcribed talking assets
    stt_backends: set[str] = set()
    for asset in proj.assets:
        _, backend = transcribe_asset(asset, app_settings)
        stt_backends.add(backend)

    # 4. If no script was provided, auto-create beats from detected speech segments so it still works!
    if not proj.beats and proj.assets:
        from cutroom.models import ScriptBeat

        idx = 1
        for asset in proj.assets:
            if asset.kind != "video":
                continue
            segs = asset.speech_segments or []
            for seg in segs:
                proj.beats.append(
                    ScriptBeat(
                        index=idx,
                        scene=asset.location or "Clip",
                        speaker=asset.speaker or asset.role,
                        text=seg.text or f"Clip segment {idx} ({asset.filename})",
                        estimated_duration=round(max(1.0, seg.end - seg.start), 2),
                    )
                )
                idx += 1

    # 5. Match & rank takes per beat
    match_takes_to_beats(proj.beats, proj.assets, proj.sync_groups, proj.settings.prefer_external_audio)

    # 6. Assemble non-destructive multi-track timeline
    proj.timeline = assemble_timeline(proj)

    snap = storage.push_revision(
        proj,
        label=f"v{len(proj.revisions) + 1} · Auto-Assemble",
        summary=(
            f"Synced {len(proj.sync_groups)} rig(s), matched {len(proj.beats)} beat(s), "
            f"assembled {len([c for c in proj.timeline.clips if c.track == 'V1'])} V1 cuts "
            f"({proj.timeline.duration:.1f}s)."
        ),
        provider="engine",
    )
    return {
        "project": proj.model_dump(mode="json"),
        "revision": snap.model_dump(mode="json"),
        "stt_backends": sorted(stt_backends),
    }


@app.patch("/api/projects/{project_id}/sync-groups/{group_id}")
def update_sync_group(project_id: str, group_id: str, body: UpdateSyncGroupBody) -> dict[str, Any]:
    proj = _require_project(project_id)
    grp = next((g for g in proj.sync_groups if g.id == group_id), None)
    if not grp:
        raise HTTPException(status_code=404, detail="Sync group not found")
    by_id = {a.id: a for a in proj.assets}

    if body.audio_master_id and body.audio_master_id in by_id:
        grp.audio_master_id = body.audio_master_id
        for mem in grp.members:
            mem.is_audio_master = mem.asset_id == body.audio_master_id

    if body.member_offsets:
        for mem in grp.members:
            if mem.asset_id in body.member_offsets:
                mem.offset_sec = round(float(body.member_offsets[mem.asset_id]), 4)
                if mem.asset_id in by_id:
                    by_id[mem.asset_id].sync_offset_sec = mem.offset_sec

    match_takes_to_beats(proj.beats, proj.assets, proj.sync_groups, proj.settings.prefer_external_audio)
    proj.timeline = assemble_timeline(proj)
    storage.save_project(proj)
    return {"project": proj.model_dump(mode="json")}


# ── Beat, Clip, Settings & Revision Controls ────────────────────────────────


@app.patch("/api/projects/{project_id}/beats/{beat_id}")
def update_beat(project_id: str, beat_id: str, body: UpdateBeatBody) -> dict[str, Any]:
    proj = _require_project(project_id)
    beat = next((b for b in proj.beats if b.id == beat_id), None)
    if not beat:
        raise HTTPException(status_code=404, detail="Beat not found")

    if body.selected_take_id is not None:
        beat.selected_take_id = body.selected_take_id
    if body.included is not None:
        beat.included = body.included
    if body.text is not None:
        beat.text = body.text
    if body.on_screen_text is not None:
        beat.on_screen_text = body.on_screen_text
    if body.broll_cue is not None:
        beat.broll_cue = body.broll_cue
    if body.speaker is not None:
        beat.speaker = body.speaker

    if body.reassemble:
        proj.timeline = assemble_timeline(proj)
        storage.push_revision(proj, label=f"Beat #{beat.index} Updated", summary=f"Updated Beat #{beat.index}", provider="user")
    else:
        storage.save_project(proj)
    return {"project": proj.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/clips/{clip_id}")
def update_clip(project_id: str, clip_id: str, body: UpdateClipBody) -> dict[str, Any]:
    proj = _require_project(project_id)
    clip = next((c for c in proj.timeline.clips if c.id == clip_id), None)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")

    by_id = {a.id: a for a in proj.assets}
    updates = body.model_dump(exclude_none=True)

    # If switching cameras within a sync group, automatically align source_start/source_end!
    if "asset_id" in updates and updates["asset_id"] != clip.asset_id and updates["asset_id"] in by_id:
        old_a = by_id.get(clip.asset_id)
        new_a = by_id[updates["asset_id"]]
        if old_a and old_a.sync_group_id and old_a.sync_group_id == new_a.sync_group_id:
            delta = old_a.sync_offset_sec - new_a.sync_offset_sec
            dur = clip.source_end - clip.source_start
            ns = max(0.0, min(max(0.0, new_a.duration - dur), round(clip.source_start + delta, 3)))
            clip.source_start = ns
            clip.source_end = round(min(new_a.duration, ns + dur), 3)
        clip.asset_id = new_a.id
        clip.label = re.sub(r"·\s*[^·]+$", f"· {new_a.role}", clip.label) if "·" in clip.label else new_a.role
        if clip.audio_asset_id and clip.audio_asset_id in by_id:
            aud = by_id[clip.audio_asset_id]
            clip.audio_offset_sec = round(new_a.sync_offset_sec - aud.sync_offset_sec, 4)
        updates.pop("asset_id")

    for field, val in updates.items():
        if field == "secondary_asset_id" and val == "":
            setattr(clip, field, None)
        elif field == "audio_asset_id" and val == "":
            setattr(clip, field, None)
        else:
            setattr(clip, field, val)

    if any(k in updates for k in ("source_start", "source_end")) and clip.track == "V1":
        reflow_v1_timeline(proj)

    # Sync caption text updates to timeline captions
    if "caption_text" in updates:
        for cap in proj.timeline.captions:
            if cap.clip_id == clip.id and not cap.is_title_card:
                cap.text = clip.caption_text
                break

    storage.push_revision(proj, label=f"Edited {clip.label}", summary=f"Adjusted {', '.join(updates.keys()) or 'camera'}", provider="user")
    return {"project": proj.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/clips/{clip_id}/split")
def split_clip(project_id: str, clip_id: str, body: SplitClipBody) -> dict[str, Any]:
    proj = _require_project(project_id)
    clip = next((c for c in proj.timeline.clips if c.id == clip_id), None)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")
    at = float(body.at_timeline_sec)
    if not (clip.timeline_start + 0.3 < at < clip.timeline_end - 0.3):
        raise HTTPException(status_code=400, detail="Playhead must be inside the clip (at least 0.3s from edges)")

    offset = round(at - clip.timeline_start, 3)
    right = clip.model_copy(deep=True)
    right.id = new_id("clip")
    right.source_start = round(clip.source_start + offset, 3)
    right.timeline_start = round(at, 3)
    clip.source_end = round(clip.source_start + offset, 3)
    clip.timeline_end = round(at, 3)

    if body.second_camera_asset_id:
        by_id = {a.id: a for a in proj.assets}
        if body.second_camera_asset_id in by_id:
            old_a = by_id.get(right.asset_id)
            new_a = by_id[body.second_camera_asset_id]
            if old_a and old_a.sync_group_id and old_a.sync_group_id == new_a.sync_group_id:
                delta = old_a.sync_offset_sec - new_a.sync_offset_sec
                dur = right.source_end - right.source_start
                right.source_start = max(0.0, round(right.source_start + delta, 3))
                right.source_end = round(min(new_a.duration, right.source_start + dur), 3)
            right.asset_id = new_a.id
            right.label = re.sub(r"·\s*[^·]+$", f"· {new_a.role}", right.label)

    proj.timeline.clips.append(right)
    reflow_v1_timeline(proj)
    storage.push_revision(proj, label=f"Split @ {at:.1f}s", summary=f"Split {clip.label} at {at:.2f}s", provider="user")
    return {"project": proj.model_dump(mode="json"), "new_clip_id": right.id}


@app.delete("/api/projects/{project_id}/clips/{clip_id}")
def delete_clip(project_id: str, clip_id: str) -> dict[str, Any]:
    proj = _require_project(project_id)
    clip = next((c for c in proj.timeline.clips if c.id == clip_id), None)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")
    proj.timeline.clips = [c for c in proj.timeline.clips if c.id != clip_id]
    proj.timeline.captions = [cap for cap in proj.timeline.captions if cap.clip_id != clip_id]
    if clip.track == "V1":
        reflow_v1_timeline(proj)
    storage.push_revision(proj, label=f"Deleted {clip.label}", summary=f"Removed {clip.label}", provider="user")
    return {"project": proj.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/settings")
def update_project_settings(project_id: str, body: dict[str, Any]) -> dict[str, Any]:
    proj = _require_project(project_id)
    reassemble_keys = {
        "pacing",
        "j_cut_ms",
        "l_cut_ms",
        "min_pause_ms",
        "auto_multicam_cuts",
        "auto_broll",
        "prefer_external_audio",
        "captions_enabled",
    }
    need_reassemble = False
    for key, val in body.items():
        if hasattr(proj.settings, key) and val is not None:
            setattr(proj.settings, key, val)
            if key in reassemble_keys:
                need_reassemble = True

    if "look" in body and body["look"] in LOOKS:
        for c in proj.timeline.clips:
            if c.track in ("V1", "V2"):
                c.look = body["look"]
    if "caption_style" in body:
        for cap in proj.timeline.captions:
            cap.style = body["caption_style"]
    if "music_volume_db" in body:
        for c in proj.timeline.clips:
            if c.track == "A2":
                c.gain_db = float(body["music_volume_db"])

    if need_reassemble and proj.beats:
        proj.timeline = assemble_timeline(proj)

    storage.push_revision(proj, label="Updated Studio Settings", summary=f"Changed {', '.join(body.keys())}", provider="user")
    return {"project": proj.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/revisions/{rev_index}/restore")
def restore_revision(project_id: str, rev_index: int) -> dict[str, Any]:
    proj = _require_project(project_id)
    try:
        proj = storage.restore_revision(proj, rev_index)
    except IndexError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"project": proj.model_dump(mode="json")}


# ── AI Director Endpoint ("Hey, we don't like this bit to fix") ─────────────


@app.post("/api/projects/{project_id}/director")
def direct_revision(project_id: str, body: DirectorBody) -> dict[str, Any]:
    proj = _require_project(project_id)
    app_settings = storage.load_app_settings()
    chosen_provider = body.provider if body.provider != "auto" else str(app_settings.get("ai_provider") or "auto")

    user_msg = DirectorMessage(
        role="user",
        content=body.prompt.strip(),
        provider=chosen_provider,
        scope=body.scope,
    )
    proj.director_chat.append(user_msg)

    summary, applied, used_provider = run_director(
        proj,
        body.prompt.strip(),
        scope=body.scope,
        provider=chosen_provider,
        app_settings=app_settings,
    )

    rev_id = None
    if applied:
        snap = storage.push_revision(
            proj,
            label=f"Director · {body.prompt.strip()[:34]}",
            summary=summary,
            provider=used_provider,
        )
        rev_id = snap.id

    assistant_msg = DirectorMessage(
        role="assistant",
        content=summary,
        provider=used_provider,
        scope=body.scope,
        operations=applied,
        revision_id=rev_id,
    )
    proj.director_chat.append(assistant_msg)
    storage.save_project(proj)

    return {
        "project": proj.model_dump(mode="json"),
        "message": assistant_msg.model_dump(mode="json"),
        "applied": applied,
        "provider": used_provider,
    }


# ── Background FFmpeg Export Pipeline ───────────────────────────────────────


def _run_export_job(project_id: str, export_id: str, req: ExportRequest) -> None:
    proj = storage.load_project(project_id)
    if not proj:
        return

    def update(pct: float, phase: str) -> None:
        with _export_lock:
            rec = _active_exports.get(export_id)
            if rec:
                rec.status = "running"
                rec.progress = round(pct, 1)
                rec.phase = phase

    try:
        update(3.0, "Preparing render graph…")
        out_dir = storage.project_export_dir(project_id)
        files = render_project(proj, req, out_dir, on_progress=update)
        with _export_lock:
            rec = _active_exports[export_id]
            rec.status = "completed"
            rec.progress = 100.0
            rec.phase = "Export complete"
            rec.files = files
            final_rec = rec.model_copy(deep=True)
        # Persist export record onto project
        latest = storage.load_project(project_id)
        if latest:
            latest.exports = [e for e in latest.exports if e.id != export_id] + [final_rec]
            storage.save_project(latest)
    except Exception as exc:
        with _export_lock:
            rec = _active_exports.get(export_id)
            if rec:
                rec.status = "failed"
                rec.phase = "Export failed"
                rec.error = str(exc)
                final_rec = rec.model_copy(deep=True)
            else:
                final_rec = ExportRecord(id=export_id, status="failed", error=str(exc))
        latest = storage.load_project(project_id)
        if latest:
            latest.exports = [e for e in latest.exports if e.id != export_id] + [final_rec]
            storage.save_project(latest)


@app.post("/api/projects/{project_id}/export")
def start_export(project_id: str, req: ExportRequest) -> dict[str, Any]:
    proj = _require_project(project_id)
    if not any(c.track == "V1" for c in proj.timeline.clips):
        raise HTTPException(status_code=400, detail="Nothing on the timeline to export yet.")
    rec = ExportRecord(status="queued", progress=0.0, phase="Queued")
    with _export_lock:
        _active_exports[rec.id] = rec
    proj.exports.append(rec)
    storage.save_project(proj)
    executor.submit(_run_export_job, project_id, rec.id, req)
    return {"export": rec.model_dump(mode="json")}


@app.get("/api/projects/{project_id}/exports/{export_id}")
def get_export_status(project_id: str, export_id: str) -> dict[str, Any]:
    with _export_lock:
        if export_id in _active_exports:
            return {"export": _active_exports[export_id].model_dump(mode="json")}
    proj = _require_project(project_id)
    rec = next((e for e in proj.exports if e.id == export_id), None)
    if not rec:
        raise HTTPException(status_code=404, detail="Export job not found")
    return {"export": rec.model_dump(mode="json")}


# ── Static Studio UI ────────────────────────────────────────────────────────


if WEB_DIR.exists():
    app.mount("/css", StaticFiles(directory=str(WEB_DIR / "css")), name="css")
    app.mount("/js", StaticFiles(directory=str(WEB_DIR / "js")), name="js")


@app.get("/", response_class=HTMLResponse)
def serve_index() -> Response:
    index_path = WEB_DIR / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>Cutroom Studio UI missing</h1>", status_code=500)
    return FileResponse(str(index_path), media_type="text/html")


def main() -> None:
    parser = argparse.ArgumentParser(description="Cutroom Studio Server")
    parser.add_argument("--host", default=os.environ.get("CUTROOM_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CUTROOM_PORT", "8780")))
    parser.add_argument("--open", action="store_true", help="Open Cutroom in the default browser")
    args = parser.parse_args()

    if args.open:
        url = f"http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.port}"
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
