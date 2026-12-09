"""Project storage, SHA-256 media cache, revision history, and settings persistence."""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import Any

from cutroom.models import Project, RevisionSnapshot, utc_now


class StudioStorage:
    """File-backed storage for Cutroom projects, cached thumbnails, uploads, and exports."""

    def __init__(self, state_dir: Path | None = None, exports_dir: Path | None = None):
        base = state_dir or Path(
            os.environ.get("CUTROOM_STATE_DIR", Path(__file__).resolve().parent.parent / "state")
        )
        self.state_dir = base.resolve()
        self.projects_dir = self.state_dir / "projects"
        self.uploads_dir = self.state_dir / "uploads"
        self.cache_dir = self.state_dir / "cache"
        self.demo_dir = self.state_dir / "demo_media"
        self.exports_dir = (
            exports_dir
            or Path(os.environ.get("CUTROOM_EXPORTS_DIR", self.state_dir.parent / "exports"))
        ).resolve()
        self.settings_file = self.state_dir / "app_settings.json"
        self._lock = threading.RLock()

        for folder in (
            self.state_dir,
            self.projects_dir,
            self.uploads_dir,
            self.cache_dir,
            self.demo_dir,
            self.exports_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

    # ── App Settings ────────────────────────────────────────────────────────

    def load_app_settings(self) -> dict[str, Any]:
        with self._lock:
            defaults: dict[str, Any] = {
                "ai_provider": "auto",
                "antigravity_model": "",
                "openrouter_model": "google/gemini-2.5-flash",
                "gemini_model": "gemini-2.5-flash",
                "openai_model": "gpt-4o-mini",
                "ollama_url": "http://localhost:11434",
                "ollama_model": "llama3.2",
                "whisper_model": "base",
                "openrouter_api_key": "",
                "gemini_api_key": "",
                "openai_api_key": "",
                "theme": "dark",
            }
            if not self.settings_file.exists():
                return defaults
            try:
                raw = json.loads(self.settings_file.read_text(encoding="utf-8"))
                defaults.update({k: v for k, v in raw.items() if v is not None})
            except (OSError, json.JSONDecodeError):
                pass
            return defaults

    def save_app_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.load_app_settings()
            for key, value in updates.items():
                if value is not None:
                    current[key] = value
            self._atomic_write_json(self.settings_file, current)
            return current

    # ── Projects ────────────────────────────────────────────────────────────

    def _project_path(self, project_id: str) -> Path:
        safe = "".join(ch for ch in project_id if ch.isalnum() or ch in ("-", "_"))
        if not safe:
            raise ValueError("Invalid project id")
        return self.projects_dir / f"{safe}.json"

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            items: list[dict[str, Any]] = []
            for path in sorted(self.projects_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    items.append(
                        {
                            "id": data["id"],
                            "name": data.get("name", "Untitled Cut"),
                            "description": data.get("description", ""),
                            "updated_at": data.get("updated_at", ""),
                            "created_at": data.get("created_at", ""),
                            "asset_count": len(data.get("assets", [])),
                            "beat_count": len(data.get("beats", [])),
                            "clip_count": len(data.get("timeline", {}).get("clips", [])),
                            "duration": data.get("timeline", {}).get("duration", 0.0),
                            "aspect_ratio": data.get("settings", {}).get("aspect_ratio", "9:16"),
                        }
                    )
                except (OSError, json.JSONDecodeError, KeyError):
                    continue
            return items

    def load_project(self, project_id: str) -> Project | None:
        with self._lock:
            path = self._project_path(project_id)
            if not path.exists():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            return Project.model_validate(data)

    def save_project(self, project: Project) -> Project:
        with self._lock:
            project.updated_at = utc_now()
            path = self._project_path(project.id)
            self._atomic_write_json(path, project.model_dump(mode="json"))
            return project

    def delete_project(self, project_id: str) -> bool:
        with self._lock:
            path = self._project_path(project_id)
            if not path.exists():
                return False
            path.unlink()
            return True

    def push_revision(
        self,
        project: Project,
        label: str,
        summary: str = "",
        provider: str = "engine",
    ) -> RevisionSnapshot:
        """Capture a versioned snapshot so users can undo, redo, or compare cuts."""
        with self._lock:
            # Truncate redo branch if we are not at the latest revision
            if 0 <= project.current_revision_index < len(project.revisions) - 1:
                project.revisions = project.revisions[: project.current_revision_index + 1]

            next_ver = (project.revisions[-1].version + 1) if project.revisions else 1
            snap = RevisionSnapshot(
                version=next_ver,
                label=label,
                summary=summary,
                provider=provider,
                timeline=project.timeline.model_copy(deep=True),
                settings=project.settings.model_copy(deep=True),
                beat_selections={b.id: b.selected_take_id for b in project.beats},
            )
            project.revisions.append(snap)
            # Keep last 40 revisions so JSON files stay snappy
            if len(project.revisions) > 40:
                project.revisions = project.revisions[-40:]
            project.current_revision_index = len(project.revisions) - 1
            self.save_project(project)
            return snap

    def restore_revision(self, project: Project, revision_index: int) -> Project:
        with self._lock:
            if revision_index < 0 or revision_index >= len(project.revisions):
                raise IndexError("Revision index out of range")
            snap = project.revisions[revision_index]
            project.timeline = snap.timeline.model_copy(deep=True)
            project.settings = snap.settings.model_copy(deep=True)
            for beat in project.beats:
                if beat.id in snap.beat_selections:
                    beat.selected_take_id = snap.beat_selections[beat.id]
            project.current_revision_index = revision_index
            self.save_project(project)
            return project

    def project_upload_dir(self, project_id: str) -> Path:
        safe = "".join(ch for ch in project_id if ch.isalnum() or ch in ("-", "_"))
        folder = self.uploads_dir / safe
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def project_export_dir(self, project_id: str) -> Path:
        safe = "".join(ch for ch in project_id if ch.isalnum() or ch in ("-", "_"))
        folder = self.exports_dir / safe
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _atomic_write_json(self, path: Path, payload: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
