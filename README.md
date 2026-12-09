# Cutroom

**Script-to-cut automated multicam, multi-take & remote-collab video studio.**

Drop in your script plus *everything* you filmed — two people at different houses, multiple cameras, messy takes, separate lav/podcast mics, B-roll, and a music bed. Cutroom syncs the cameras and mics at each location, scores and picks the best takes against every line of your script, cuts a clean multi-track timeline, and lets you revise any moment with plain-language notes (*"swap this bit to take 2, cut to the wide angle, punch in 15%"*).

Runs natively on **macOS (Apple Silicon / Intel GPU via VideoToolbox)**, **Windows/Linux**, or **self-hosted in Docker (CPU or NVIDIA T1000 NVENC)**.

---

## What It Does

* **Multi-House & Multi-Cam Audio Sync** — Uses FFT acoustic cross-correlation to automatically cluster cameras and external mics recorded in the *same room* (e.g., Denby's Cam A + Wide B-Cam + Lav Mic at House A), while keeping separately recorded remote shoots (e.g., Connor at House B) independent. Automatically routes dialogue to the cleanest synced mic.
* **Script-to-Take Matching & 5-Axis Scoring** — Paste any AI-generated script (`DENBY:`, `CONNOR:`, `## HOOK`, `[B-ROLL: ...]`, `[TEXT: ...]`). Cutroom scores every candidate take on script fidelity (auto-rejecting flubbed restarts), audio SNR, pacing, sharpness, and speaker match — keeping alternate takes one click away.
* **Non-Destructive Multi-Track NLE** — Real-time synchronized program monitor + 5-track timeline (`V3 Captions`, `V2 B-Roll`, `V1 Main Cut`, `A1 Synced Voice/Mic`, `A2 Ducked Music Bed`) with J/L-cut overlaps, auto split-screen for two-person lines, calibrated film looks, safe-zone guides, razor split, trim handles, and full undoable revision history.
* **"Hey, Fix This Bit" AI Director** — Click any beat, clip, or mark an `I` / `O` range and tell Cutroom what to change. Supports:
  * **Antigravity** (`google-antigravity` Python SDK or `agy` CLI)
  * **Claude Code CLI** (`claude`) & **Codex CLI** (`codex`) using your existing subscriptions
  * **Google Gemini**, **OpenRouter**, **OpenAI**, and **Ollama** (local LLM)
  * **Built-in Offline Smart Director** (zero API keys required — works out of the box)
* **GPU-Accelerated Export + NLE Handoff** — Renders 9:16 Reels/Shorts, 16:9 YouTube, 4:5 Feed, and 1:1 Square simultaneously with `-14 LUFS` loudness normalization, burned-in styled captions, and **`.fcpxml` / `.edl` / `.srt`** exports so you can also open any assembled cut directly in DaVinci Resolve, Final Cut Pro, or Premiere Pro.

---

## Quick Start on MacBook (Apple VideoToolbox GPU)

Cutroom automatically probes and uses **Apple VideoToolbox** hardware decoding and encoding (`h264_videotoolbox` / `hevc_videotoolbox`) on Apple Silicon (M1/M2/M3/M4) and Intel Macs.

### Option A — One-Click Launcher (Fastest)
1. Install FFmpeg if you haven't already:
   ```bash
   brew install ffmpeg
   ```
2. Double-click **`Start Cutroom.command`** (or run from terminal):
   ```bash
   chmod +x "Start Cutroom.command"
   ./"Start Cutroom.command"
   ```
   Want a standalone native macOS window without opening a browser tab? Install `pywebview` into `.venv`:
   ```bash
   .venv/bin/pip install pywebview
   ```

### Option B — Native Electron Desktop App (macOS / Windows / Linux)
Includes native macOS frameless vibrant titlebar (`hiddenInset`), native menu bar, and automatic engine lifecycle management:
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cd desktop && npm install && npm start
```
To package a `.dmg` for macOS or installer for Windows:
```bash
cd desktop && npm run dist:mac   # or npm run dist:win
```

### Option C — Windows Quick Start
```bat
winget install Python.Python.3.12
winget install Gyan.FFmpeg
```
Then double-click **`Start Cutroom.bat`**.

---

## Super-Simple Docker Compose

### 1. Standard (CPU)
```bash
docker compose up -d --build
```
Open **`http://<your-server>:8780`**.

```yaml
services:
  cutroom:
    build: .
    container_name: cutroom
    restart: unless-stopped
    ports:
      - "8780:8780"
    volumes:
      - ./media:/media
      - ./exports:/exports
      - ./state:/state
    environment:
      CUTROOM_ENCODER: auto
```

### 2. NVIDIA GPU (Quadro T1000 / NVENC in Docker)
Make sure the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) is installed on your Docker host (TrueNAS / Ubuntu / Arcane / Portainer), then run:

```bash
docker compose -f docker-compose.nvidia.yml up -d --build
```

`docker-compose.nvidia.yml` passes `NVIDIA_DRIVER_CAPABILITIES=compute,video,utility` and reserves the GPU with `[gpu, video]` capabilities so Cutroom's hardware detector automatically probes your **NVIDIA T1000** (`h264_nvenc` / `hevc_nvenc` + CUDA hardware decode) and shows **`GPU · NVIDIA T1000`** in the top bar.

If a specific clip uses a codec the GPU can't hardware-decode, Cutroom falls back to CPU automatically for that clip without failing the export.

---

## AI Director & Optional Local Transcription

Cutroom works completely offline out of the box using its built-in Smart Director and acoustic VAD aligner. To unlock full LLM directing and offline word-level speech transcription:

```bash
# Antigravity Python SDK (first-class Director integration)
.venv/bin/pip install google-antigravity

# Local offline word-level Whisper transcription
.venv/bin/pip install faster-whisper
```

Or open **Settings (⚙)** in the top bar to pick **Antigravity**, **Claude Code CLI**, **Codex CLI**, **Ollama**, or save a **Gemini / OpenRouter / OpenAI** API key locally.

---

## Try the Built-in TRADES Demo

On first launch (or anytime via **TRADES Demo** in the top bar), Cutroom synthesizes a real playable multi-house project using FFmpeg:
* **House A (Denby):** `Cam A` + acoustically synced `B-Cam Wide` (`+450ms` real offset) + clean synced `Lav Mic` — including a stumbled Take 1 that Cutroom automatically rejects in favor of Take 2.
* **House B (Connor):** Independently recorded `Cam A` + synced `Studio Mic` (`-280ms` offset) with multiple takes.
* **B-Roll + Music Bed:** Studio gear cutaway + auto-ducked lo-fi groove.

---

## Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `Space` | Play / Pause |
| `J` / `K` / `L` | Shuttle back / Stop / Forward (1x–2x) |
| `←` / `→` | Jump to previous / next cut |
| `I` / `O` | Mark In / Out range (scopes AI Director & loops playback) |
| `S` | Razor split V1 clip at playhead |
| `Del` / `Backspace` | Delete selected clip & close gap |
| `⌘Z` / `⌘⇧Z` | Undo / Redo revision snapshot |
| `⌘E` | Open Export Studio |
| `?` | Show shortcuts cheat sheet |

---

## Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `CUTROOM_HOST` | `127.0.0.1` | Bind host (`0.0.0.0` in Docker) |
| `CUTROOM_PORT` | `8780` | HTTP port |
| `CUTROOM_ENCODER` | `auto` | `auto`, `videotoolbox`, `nvenc`, or `cpu` |
| `CUTROOM_STATE_DIR` | `./state` | Projects, thumbnails, uploads, settings |
| `CUTROOM_EXPORTS_DIR` | `./exports` | Rendered MP4/MOV, SRT, FCPXML, EDL |
| `GEMINI_API_KEY` | *(optional)* | Google Gemini API key for AI Director |
| `OPENROUTER_API_KEY` | *(optional)* | OpenRouter API key for AI Director |
| `OPENAI_API_KEY` | *(optional)* | OpenAI API key for AI Director & Whisper STT |
