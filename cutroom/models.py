"""Data models for Cutroom projects, media, sync groups, scripts, takes, timelines, and revisions."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def new_id(prefix: str = "") -> str:
    short = uuid4().hex[:10]
    return f"{prefix}_{short}" if prefix else short


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


AssetKind = Literal["video", "audio", "music", "broll"]
AspectRatio = Literal["9:16", "16:9", "4:5", "1:1"]
FramingMode = Literal["crop", "smart_fit", "bars"]
LayoutMode = Literal["single", "split_v", "split_h", "pip"]
PacingStyle = Literal["snappy", "conversational", "cinematic"]
CaptionStyle = Literal["editorial", "reels_bold", "minimal", "kinetic", "off"]
TransitionKind = Literal["cut", "crossfade", "dip_black", "whip"]


class SpeechSegment(BaseModel):
    start: float
    end: float
    text: str = ""
    confidence: float = 1.0
    words: list[dict[str, Any]] = Field(default_factory=list)


class MediaAsset(BaseModel):
    id: str = Field(default_factory=lambda: new_id("ast"))
    filename: str
    path: str
    sha256: str = ""
    kind: AssetKind = "video"
    role: str = "A-Cam"  # A-Cam, B-Cam, Close-Up, Lav Mic, Podcast Mic, B-Roll, Music
    speaker: str = ""  # e.g., "Denby", "Connor", "Both"
    location: str = ""  # e.g., "House A", "House B", "Studio"
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 30.0
    has_video: bool = False
    has_audio: bool = False
    codec: str = ""
    size_bytes: int = 0
    lufs: float = -23.0
    peak_db: float = -3.0
    snr_db: float = 20.0
    sharpness_score: float = 0.8
    poster_url: str = ""
    filmstrip_url: str = ""
    waveform: list[float] = Field(default_factory=list)  # normalized 0..1 peak bins
    speech_segments: list[SpeechSegment] = Field(default_factory=list)
    transcript: str = ""
    sync_group_id: str | None = None
    sync_offset_sec: float = 0.0  # offset relative to sync group master
    sync_confidence: float = 0.0
    notes: str = ""
    created_at: str = Field(default_factory=utc_now)


class SyncGroupMember(BaseModel):
    asset_id: str
    offset_sec: float = 0.0
    confidence: float = 1.0
    is_audio_master: bool = False
    is_primary_cam: bool = False


class SyncGroup(BaseModel):
    id: str = Field(default_factory=lambda: new_id("grp"))
    name: str
    location: str = ""
    speaker: str = ""
    master_asset_id: str
    audio_master_id: str
    members: list[SyncGroupMember] = Field(default_factory=list)


class TakeCandidate(BaseModel):
    id: str = Field(default_factory=lambda: new_id("take"))
    beat_id: str
    asset_id: str
    audio_asset_id: str | None = None  # external synced mic if better than camera audio
    sync_group_id: str | None = None
    source_start: float
    source_end: float
    transcript: str = ""
    score: float = 0.0
    score_breakdown: dict[str, float] = Field(default_factory=dict)
    take_number: int = 1
    label: str = ""
    alternate_cameras: list[str] = Field(default_factory=list)


class ScriptBeat(BaseModel):
    id: str = Field(default_factory=lambda: new_id("beat"))
    index: int
    scene: str = "Scene 1"
    speaker: str = ""
    text: str
    direction: str = ""
    broll_cue: str = ""
    on_screen_text: str = ""
    target_energy: Literal["hook", "high", "normal", "calm", "outro"] = "normal"
    estimated_duration: float = 3.0
    selected_take_id: str | None = None
    takes: list[TakeCandidate] = Field(default_factory=list)
    included: bool = True


class TimelineClip(BaseModel):
    id: str = Field(default_factory=lambda: new_id("clip"))
    track: Literal["V1", "V2", "A1", "A2"] = "V1"
    beat_id: str | None = None
    take_id: str | None = None
    asset_id: str
    secondary_asset_id: str | None = None  # used for split-screen / PiP
    audio_asset_id: str | None = None  # synced external mic for V1 clips
    audio_offset_sec: float = 0.0  # sync offset between video asset and audio_asset_id
    label: str = ""
    speaker: str = ""
    location: str = ""
    source_start: float = 0.0
    source_end: float = 3.0
    timeline_start: float = 0.0
    timeline_end: float = 3.0
    framing: FramingMode = "crop"
    layout: LayoutMode = "single"
    zoom: float = 1.0
    pan_x: float = 0.0  # -1..1
    pan_y: float = 0.0  # -1..1
    look: str = "natural"
    gain_db: float = 0.0
    muted: bool = False
    j_cut_sec: float = 0.0  # audio leads video by this many seconds
    l_cut_sec: float = 0.0  # audio trails video by this many seconds
    transition_in: TransitionKind = "cut"
    transition_duration: float = 0.25
    camera_options: list[str] = Field(default_factory=list)
    caption_text: str = ""
    on_screen_text: str = ""


class CaptionCue(BaseModel):
    id: str = Field(default_factory=lambda: new_id("cap"))
    beat_id: str | None = None
    clip_id: str | None = None
    start: float
    end: float
    text: str
    speaker: str = ""
    is_title_card: bool = False
    style: CaptionStyle = "editorial"


class EditSettings(BaseModel):
    aspect_ratio: AspectRatio = "9:16"
    pacing: PacingStyle = "snappy"
    look: str = "natural"
    caption_style: CaptionStyle = "editorial"
    captions_enabled: bool = True
    j_cut_ms: int = 120
    l_cut_ms: int = 100
    min_pause_ms: int = 180
    target_lufs: float = -14.0
    music_volume_db: float = -18.0
    music_duck_db: float = -10.0
    auto_multicam_cuts: bool = True
    auto_broll: bool = True
    prefer_external_audio: bool = True


class TimelineState(BaseModel):
    duration: float = 0.0
    clips: list[TimelineClip] = Field(default_factory=list)
    captions: list[CaptionCue] = Field(default_factory=list)


class DirectorMessage(BaseModel):
    id: str = Field(default_factory=lambda: new_id("msg"))
    role: Literal["user", "assistant"]
    content: str
    provider: str = "local"
    scope: dict[str, Any] = Field(default_factory=dict)
    operations: list[dict[str, Any]] = Field(default_factory=list)
    revision_id: str | None = None
    created_at: str = Field(default_factory=utc_now)


class RevisionSnapshot(BaseModel):
    id: str = Field(default_factory=lambda: new_id("rev"))
    version: int
    label: str
    summary: str = ""
    provider: str = "engine"
    created_at: str = Field(default_factory=utc_now)
    timeline: TimelineState
    settings: EditSettings
    beat_selections: dict[str, str | None] = Field(default_factory=dict)


class ExportRequest(BaseModel):
    aspect_ratios: list[AspectRatio] = Field(default_factory=lambda: ["9:16"])
    resolution: Literal[720, 1080, 1440, 2160] = 1080
    fps: Literal[24, 30, 60] = 30
    codec: Literal["h264", "hevc", "prores"] = "h264"
    quality: Literal["draft", "standard", "high"] = "standard"
    burn_captions: bool = True
    normalize_audio: bool = True
    export_srt: bool = True
    export_fcpxml: bool = True
    export_edl: bool = False
    output_name: str = ""


class ExportRecord(BaseModel):
    id: str = Field(default_factory=lambda: new_id("exp"))
    created_at: str = Field(default_factory=utc_now)
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    progress: float = 0.0
    phase: str = "Queued"
    files: list[dict[str, Any]] = Field(default_factory=list)
    error: str = ""
    log_tail: str = ""


class Project(BaseModel):
    id: str = Field(default_factory=lambda: new_id("proj"))
    name: str = "Untitled Cut"
    description: str = ""
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
    raw_script: str = ""
    assets: list[MediaAsset] = Field(default_factory=list)
    sync_groups: list[SyncGroup] = Field(default_factory=list)
    beats: list[ScriptBeat] = Field(default_factory=list)
    settings: EditSettings = Field(default_factory=EditSettings)
    timeline: TimelineState = Field(default_factory=TimelineState)
    revisions: list[RevisionSnapshot] = Field(default_factory=list)
    current_revision_index: int = -1
    director_chat: list[DirectorMessage] = Field(default_factory=list)
    exports: list[ExportRecord] = Field(default_factory=list)
