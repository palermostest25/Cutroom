"""End-to-end automated test suite for Cutroom backend, sync engine, AI director, and FFmpeg renderer."""
from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from cutroom.demo import TRADES_SCRIPT, create_trades_demo_project
from cutroom.director import run_director
from cutroom.models import ExportRequest
from cutroom.renderer import render_project
from cutroom.script_parser import parse_script
from cutroom.storage import StudioStorage
import server


def test_script_parser_extracts_speakers_cues_and_scenes():
    beats = parse_script(TRADES_SCRIPT)
    assert len(beats) == 6
    assert beats[0].speaker == "Denby"
    assert beats[0].on_screen_text == "HEY, WE'RE TRADES"
    assert beats[0].target_energy == "hook"
    assert beats[1].speaker == "Connor"
    assert "decks" in beats[2].broll_cue.lower()
    assert beats[-1].speaker == "Both"
    assert beats[-1].on_screen_text == "DROP A FOLLOW · @TRADES"


def test_full_demo_sync_match_assemble_director_and_ffmpeg_render(tmp_path: Path):
    storage = StudioStorage(state_dir=tmp_path / "state", exports_dir=tmp_path / "exports")
    proj = create_trades_demo_project(storage)

    # 1. Verify acoustic cross-correlation discovered 2 separate house rigs (House A & House B)
    assert len(proj.sync_groups) == 2
    house_a = next((g for g in proj.sync_groups if "denby" in g.name.lower()), None)
    house_b = next((g for g in proj.sync_groups if "connor" in g.name.lower()), None)
    assert house_a is not None and len(house_a.members) == 3  # Cam A + Cam B Wide + Lav Mic
    assert house_b is not None and len(house_b.members) == 2  # Cam A + Studio Mic

    # Check Cam B Wide offset is close to +0.45s (or -0.45s depending on sign convention)
    by_id = {a.id: a for a in proj.assets}
    cam_b_mem = next(m for m in house_a.members if "cam_b" in by_id[m.asset_id].filename.lower() or "camb" in by_id[m.asset_id].filename.lower())
    assert abs(abs(cam_b_mem.offset_sec) - 0.45) < 0.08, f"Unexpected sync offset: {cam_b_mem.offset_sec}"

    # Verify external lav/studio mics were chosen as Audio Masters automatically!
    assert by_id[house_a.audio_master_id].kind == "audio"
    assert by_id[house_b.audio_master_id].kind == "audio"

    # 2. Verify Take Matcher rejected Denby's flubbed Take 1 in favor of clean Take 2 for Beat #1!
    beat1 = proj.beats[0]
    selected_take = next(t for t in beat1.takes if t.id == beat1.selected_take_id)
    assert "wait sorry" not in selected_take.transcript.lower()
    assert len(beat1.takes) >= 2

    # 3. Verify Timeline Assembly created V1, V2 B-Roll, A2 Music, and V3 Captions
    v1 = [c for c in proj.timeline.clips if c.track == "V1"]
    v2 = [c for c in proj.timeline.clips if c.track == "V2"]
    a2 = [c for c in proj.timeline.clips if c.track == "A2"]
    assert len(v1) >= 6
    assert len(v2) >= 1
    assert len(a2) == 1
    assert len(proj.timeline.captions) >= 6
    assert proj.timeline.duration > 15.0

    # 4. Verify AI Director (local smart mode) applies scoped edits cleanly
    summary, applied, prov = run_director(
        proj,
        "Punch in 20% and apply Kodak Warm look",
        scope={"clip_id": v1[0].id},
        provider="local",
    )
    assert prov == "local"
    assert len(applied) >= 2
    assert v1[0].zoom == 1.2
    assert v1[0].look == "film_warm"

    # 5. Verify REAL FFmpeg MP4 + SRT + FCPXML render succeeds end-to-end!
    req = ExportRequest(
        aspect_ratios=["9:16"],
        resolution=720,
        fps=24,
        codec="h264",
        quality="draft",
        burn_captions=True,
        normalize_audio=True,
        export_srt=True,
        export_fcpxml=True,
        export_edl=True,
    )
    files = render_project(proj, req, tmp_path / "out")
    kinds = {f["kind"] for f in files}
    assert {"video", "srt", "fcpxml", "edl"} <= kinds
    mp4 = next(f for f in files if f["kind"] == "video")
    assert Path(mp4["path"]).exists()
    assert Path(mp4["path"]).stat().st_size > 20_000

    # 6. Verify short-GOP editing proxy builds cleanly for smooth preview scrubbing
    from cutroom.proxy import generate_proxy

    first_video = next(a for a in proj.assets if a.has_video)
    proxy_file = generate_proxy(Path(first_video.path), storage.cache_dir, first_video.sha256)
    assert proxy_file is not None and proxy_file.exists() and proxy_file.stat().st_size > 5_000


def test_fastapi_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(server, "storage", StudioStorage(state_dir=tmp_path / "st", exports_dir=tmp_path / "ex"))
    client = TestClient(server.app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["app"] == "Cutroom"

    r_sys = client.get("/api/system")
    assert r_sys.status_code == 200
    sys_data = r_sys.json()
    assert sys_data["ffmpeg_available"] is True
    assert any(p["id"] == "antigravity" for p in sys_data["providers"])
    assert "gpu" in sys_data

    # Create demo via API & test director + revision restore
    r_demo = client.post("/api/projects/demo/trades")
    assert r_demo.status_code == 200
    proj = r_demo.json()["project"]
    pid = proj["id"]
    assert len(proj["beats"]) == 6

    r_dir = client.post(
        f"/api/projects/{pid}/director",
        json={"prompt": "Switch to 16:9 and lower the music", "provider": "local", "scope": {}},
    )
    assert r_dir.status_code == 200
    updated = r_dir.json()["project"]
    assert updated["settings"]["aspect_ratio"] == "16:9"
    assert len(updated["revisions"]) == 2

    # Undo back to v1
    r_undo = client.post(f"/api/projects/{pid}/revisions/0/restore")
    assert r_undo.status_code == 200
    assert r_undo.json()["project"]["settings"]["aspect_ratio"] == "9:16"


def test_password_auth_and_mapped_media_dir(tmp_path: Path, monkeypatch):
    media_dir = tmp_path / "footage"
    media_dir.mkdir()
    (media_dir / "HouseA_Clip.mp4").write_bytes(b"fake")

    monkeypatch.setattr(server, "storage", StudioStorage(state_dir=tmp_path / "st", exports_dir=tmp_path / "ex"))
    monkeypatch.setenv("CUTROOM_PASSWORD", "trades-secret-42")
    monkeypatch.setenv("CUTROOM_MEDIA_DIR", str(media_dir))
    server._login_failures.clear()

    client = TestClient(server.app)

    # Health stays open for Docker/TrueNAS healthcheck
    assert client.get("/api/health").status_code == 200

    # Unauthenticated root redirects to /login; API returns 401
    r_root = client.get("/", follow_redirects=False)
    assert r_root.status_code == 302
    assert r_root.headers["location"] == "/login"
    assert client.get("/api/system").status_code == 401
    assert client.get("/login").status_code == 200

    # Wrong password rejected
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401

    # Right password sets HttpOnly session cookie and unlocks API + mapped /media browser
    r_ok = client.post("/api/login", json={"password": "trades-secret-42"})
    assert r_ok.status_code == 200
    r_sys = client.get("/api/system")
    assert r_sys.status_code == 200
    assert r_sys.json()["auth_enabled"] is True

    r_fs = client.get("/api/fs/browse")
    assert r_fs.status_code == 200
    assert r_fs.json()["current"] == str(media_dir)
    assert any(e["name"] == "HouseA_Clip.mp4" for e in r_fs.json()["entries"])

    # Logout clears session
    assert client.post("/api/logout").status_code == 200
    assert client.get("/api/system").status_code == 401

