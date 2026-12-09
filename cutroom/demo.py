"""Real playable 'Hey, We're TRADES' multi-house, multi-cam, multi-take demo generator.

Uses FFmpeg + NumPy to synthesize realistic studio video & audio files on disk:
- House A (Denby): Cam A + acoustically synced Cam B (0.45s offset!) + synced clean Lav Mic WAV
  with MULTIPLE takes (including a stumbled Take 1 and nailed Take 2!)
- House B (Connor): Cam A + acoustically synced Studio Mic WAV recorded completely separately
  with multiple takes of Connor's lines
- Studio B-Roll MP4 + Warm Lo-Fi Groove Music Bed WAV

Every part of Cutroom (FFprobe, acoustic cross-correlation sync, 5-axis take scoring,
multi-cam switching, split-screen, AI Director, and real MP4 FFmpeg export) runs for real!
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import wave

import numpy as np

from cutroom.assembler import assemble_timeline
from cutroom.matcher import match_takes_to_beats
from cutroom.models import Project, SpeechSegment
from cutroom.probe import probe_asset
from cutroom.script_parser import parse_script
from cutroom.storage import StudioStorage
from cutroom.sync import cluster_and_sync_assets

TRADES_SCRIPT = """## HOOK
[TEXT: HEY, WE'RE TRADES]
DENBY (energetic): Yo! We're TRADES — two mates making music and videos from two completely different houses.

CONNOR (grinning): And honestly, half the time we're filming on three different cameras and two separate mics just to get one clean thirty-second clip.

## THE PROBLEM
[B-ROLL: Studio decks, controller & waveform monitor]
DENBY: Usually that means dragging five hours of raw takes into an editor, syncing every lav mic by hand, and praying we didn't leave in the take where I forgot my own name.

## THE FIX
CONNOR (fast): So now we just dump every camera, every messy take, every mic track, and the script straight into Cutroom.

DENBY (punchy): It syncs the cameras at each house, finds the best takes automatically, cuts between us, and lets us tweak any bit with one note.

## OUTRO
[TEXT: DROP A FOLLOW · @TRADES]
BOTH (hype): Welcome to TRADES — let's build something loud.
"""


def _write_wav(path: Path, samples: np.ndarray, sr: int = 24000) -> None:
    clipped = np.clip(samples, -0.95, 0.95)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def _synth_voice_cadence(
    duration: float,
    sr: int,
    base_freq: float,
    utterances: list[tuple[float, float, int]],
    noise_level: float = 0.008,
    seed: int = 1,
) -> np.ndarray:
    """Generate distinct speech-like formant cadence with unmistakable acoustic sync peaks."""
    rng = np.random.default_rng(seed)
    n = int(round(duration * sr))
    out = rng.normal(0.0, noise_level, size=n).astype(np.float32)

    for start, end, pattern_seed in utterances:
        i0 = max(0, int(round(start * sr)))
        i1 = min(n, int(round(end * sr)))
        if i1 <= i0:
            continue
        ur = np.random.default_rng(pattern_seed)
        t = np.linspace(0.0, (i1 - i0) / sr, i1 - i0, endpoint=False, dtype=np.float32)
        # Syllable modulation (~4.5–6.5 Hz) with unique rhythmic bursts so cross-correlation locks sharply
        syl_rate = 4.6 + float(ur.random()) * 1.8
        syl_env = 0.55 + 0.45 * np.sin(2 * np.pi * syl_rate * t + float(ur.random()) * 6.28)
        syl_env *= np.clip(np.sin(2 * np.pi * (syl_rate * 0.41) * t + 0.5) + 0.65, 0.12, 1.0)
        # Fade edges cleanly
        fade = min(int(0.04 * sr), (i1 - i0) // 4)
        if fade > 1:
            syl_env[:fade] *= np.linspace(0.0, 1.0, fade)
            syl_env[-fade:] *= np.linspace(1.0, 0.0, fade)
        # Pitch contour + harmonics
        f0 = base_freq * (1.0 + 0.09 * np.sin(2 * np.pi * 1.3 * t) + 0.04 * np.cos(2 * np.pi * 3.1 * t))
        phase = 2 * np.pi * np.cumsum(f0) / sr
        voice = (
            0.55 * np.sin(phase)
            + 0.28 * np.sin(2.0 * phase + 0.3)
            + 0.14 * np.sin(3.0 * phase + 1.1)
            + 0.06 * np.sin(5.0 * phase)
        )
        # Add crisp consonant-like sync transients every ~0.35s
        clicks = np.zeros_like(t)
        step = max(1, int(0.32 * sr))
        for k in range(int(0.08 * sr), len(t) - 60, step):
            burst_len = min(48, len(t) - k)
            clicks[k : k + burst_len] = ur.normal(0.0, 0.32, size=burst_len) * np.hanning(burst_len)
        out[i0:i1] += ((0.38 * voice + clicks) * syl_env).astype(np.float32)

    return out


def _synth_music_bed(duration: float, sr: int = 24000) -> np.ndarray:
    """Warm lo-fi chord progression + soft kick pulse for A2 music bed."""
    n = int(round(duration * sr))
    t = np.linspace(0.0, duration, n, endpoint=False, dtype=np.float32)
    chords = [
        (220.0, 261.63, 329.63, 392.0),  # Am7
        (174.61, 220.0, 261.63, 329.63),  # Fmaj7
        (130.81, 196.0, 246.94, 329.63),  # Cmaj7
        (196.0, 246.94, 293.66, 392.0),  # G6
    ]
    out = np.zeros(n, dtype=np.float32)
    bar_sec = 2.4
    for i in range(int(duration / bar_sec) + 1):
        c0 = int(i * bar_sec * sr)
        c1 = min(n, int((i + 1) * bar_sec * sr))
        if c1 <= c0:
            continue
        tb = t[c0:c1] - t[c0]
        freqs = chords[i % len(chords)]
        pad = sum(np.sin(2 * np.pi * f * tb) for f in freqs) * 0.085
        env = np.minimum(1.0, tb / 0.15) * np.minimum(1.0, (bar_sec - tb) / 0.15 + 0.05)
        out[c0:c1] += (pad * np.clip(env, 0.0, 1.0)).astype(np.float32)

    # Gentle warm 100 BPM kick pulse
    beat_sec = 0.6
    for b in range(int(duration / beat_sec)):
        k0 = int(b * beat_sec * sr)
        klen = min(int(0.14 * sr), n - k0)
        if klen > 10:
            tk = np.linspace(0.0, klen / sr, klen, endpoint=False, dtype=np.float32)
            kf = 110.0 * np.exp(-tk * 26.0) + 42.0
            kick = np.sin(2 * np.pi * np.cumsum(kf) / sr) * np.exp(-tk * 18.0) * 0.22
            out[k0 : k0 + klen] += kick.astype(np.float32)
    return out


def _render_studio_clip(
    out_mp4: Path,
    wav_path: Path,
    duration: float,
    bg_hex: str,
    accent_hex: str,
    title: str,
    subtitle: str,
    cam_badge: str,
    width: int = 720,
    height: int = 1280,
) -> None:
    """Generate a clean, legible studio-styled synthetic camera video with animated audio scope & TC."""
    esc_title = title.replace(":", "\\:").replace("'", "")
    esc_sub = subtitle.replace(":", "\\:").replace("'", "")
    esc_cam = cam_badge.replace(":", "\\:").replace("'", "")

    # Rich editorial studio monitor card with moving waveform visualization so live playback feels alive
    vf = (
        f"[0:a]showwaves=s={width}x220:mode=cline:rate=30:colors={accent_hex}@0.92[wave];"
        f"color=c={bg_hex}:s={width}x{height}:r=30:d={duration:.3f},"
        f"drawbox=x=36:y=36:w={width-72}:h={height-72}:color=white@0.12:t=2,"
        f"drawbox=x=64:y=84:w=18:h=18:color={accent_hex}:t=fill,"
        f"drawtext=text='{esc_cam}':x=96:y=80:fontsize=26:fontcolor=white@0.88,"
        f"drawtext=text='{esc_title}':x=(w-text_w)/2:y={int(height*0.36)}:fontsize=58:fontcolor=white,"
        f"drawtext=text='{esc_sub}':x=(w-text_w)/2:y={int(height*0.43)}:fontsize=28:fontcolor=white@0.72,"
        f"drawbox=x=80:y={int(height*0.50)}:w={width-160}:h=2:color={accent_hex}@0.55:t=fill[bg];"
        f"[bg][wave]overlay=0:{int(height*0.56)}:shortest=1,format=yuv420p[vout]"
    )
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(wav_path),
        "-filter_complex",
        vf,
        "-map",
        "[vout]",
        "-map",
        "0:a",
        "-t",
        f"{duration:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "24",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Demo clip gen failed ({out_mp4.name}): {proc.stderr.decode('utf-8', 'replace')[-300:]}")


def _render_broll_clip(out_mp4: Path, duration: float = 6.0) -> None:
    """Generate a kinetic horizontal B-roll studio gear cutaway clip."""
    vf = (
        f"color=c=#191c22:s=1280x720:r=30:d={duration:.3f},"
        f"drawbox=x=40:y=40:w=1200:h=640:color=#b59a4a@0.35:t=2,"
        f"drawbox=x='120+80*sin(t*1.6)':y=250:w=220:h=220:color=#e0533c@0.28:t=fill,"
        f"drawbox=x='880-80*cos(t*1.3)':y=250:w=220:h=220:color=#3da58a@0.28:t=fill,"
        f"drawtext=text='B-ROLL · STUDIO DECKS & TIMELINE':x=(w-text_w)/2:y=320:fontsize=42:fontcolor=#f4f1e9,"
        f"drawtext=text='TRADES SESSION FOOTAGE · 24FPS':x=(w-text_w)/2:y=382:fontsize=24:fontcolor=#b59a4a,"
        f"format=yuv420p"
    )
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            vf,
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "24",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Demo B-roll gen failed: {proc.stderr.decode('utf-8', 'replace')[-250:]}")


def ensure_demo_media(demo_dir: Path) -> dict[str, dict[str, object]]:
    """Generate (or reuse cached) realistic multi-house, multi-cam, multi-take TRADES demo media."""
    demo_dir.mkdir(parents=True, exist_ok=True)
    sr = 24000

    denby_cam_a = demo_dir / "Denby_HouseA_CamA.mp4"
    denby_cam_b = demo_dir / "Denby_HouseA_CamB_Wide.mp4"
    denby_lav = demo_dir / "Denby_HouseA_LavMic.wav"
    connor_cam_a = demo_dir / "Connor_HouseB_CamA.mp4"
    connor_mic = demo_dir / "Connor_HouseB_StudioMic.wav"
    broll_mp4 = demo_dir / "TRADES_BRoll_DecksAndGear.mp4"
    music_wav = demo_dir / "TRADES_MusicBed_LoFiGroove.wav"

    # Denby House A timeline (26s total, with multiple takes including a flubbed Take 1!)
    denby_segs = [
        (0.6, 3.7, 101, "Wait sorry uh Yo we're TRADES two mates making — hold on let me go again."),
        (4.5, 8.7, 102, "Yo! We're TRADES — two mates making music and videos from two completely different houses."),
        (9.7, 15.6, 103, "Usually that means dragging five hours of raw takes into an editor, syncing every lav mic by hand, and praying we didn't leave in the take where I forgot my own name."),
        (16.6, 21.6, 104, "It syncs the cameras at each house, finds the best takes automatically, cuts between us, and lets us tweak any bit with one note."),
        (22.4, 25.3, 105, "Welcome to TRADES — let's build something loud."),
    ]
    # Connor House B timeline (18s total, recorded completely separately at House B!)
    connor_segs = [
        (0.7, 5.4, 201, "And honestly, half the time we're filming on three different cameras and two separate mics just to get one clean thirty-second clip."),
        (6.3, 10.1, 202, "So now we just dump every camera, every messy take, every mic track, and the script straight into Cutroom."),
        (11.0, 14.3, 203, "So now we just dump every camera, every messy take, every mic track, and the script straight into Cutroom!"),
        (15.0, 17.5, 204, "Welcome to TRADES — let's build something loud."),
    ]

    if not all(p.exists() for p in (denby_cam_a, denby_cam_b, denby_lav, connor_cam_a, connor_mic, broll_mp4, music_wav)):
        # 1. House A Master Audio (Clean Lav Mic) + Scratch Camera Audio (noisier) + Cam B started 0.45s later!
        denby_dur = 26.0
        denby_master = _synth_voice_cadence(
            denby_dur,
            sr,
            base_freq=145.0,
            utterances=[(s, e, sd) for s, e, sd, _ in denby_segs],
            noise_level=0.0025,
            seed=11,
        )
        _write_wav(denby_lav, denby_master * 0.95, sr)

        rng = np.random.default_rng(77)
        denby_cam_a_wav = demo_dir / "_denby_cama_tmp.wav"
        cam_a_audio = denby_master * 0.72 + rng.normal(0.0, 0.022, size=denby_master.size).astype(np.float32)
        _write_wav(denby_cam_a_wav, cam_a_audio, sr)

        # Cam B starts 0.45s AFTER Cam A (so cross-correlation genuinely discovers offset = +0.45s!)
        offset_samples = int(round(0.45 * sr))
        cam_b_audio = denby_master[offset_samples:] * 0.68 + rng.normal(0.0, 0.026, size=denby_master.size - offset_samples).astype(np.float32)
        denby_cam_b_wav = demo_dir / "_denby_camb_tmp.wav"
        _write_wav(denby_cam_b_wav, cam_b_audio, sr)

        _render_studio_clip(
            denby_cam_a,
            denby_cam_a_wav,
            denby_dur,
            bg_hex="#1c1814",
            accent_hex="#d98a3c",
            title="DENBY · CAM A",
            subtitle="HOUSE A · CLOSE STUDIO SHOT",
            cam_badge="REC  A-CAM  HOUSE A",
        )
        _render_studio_clip(
            denby_cam_b,
            denby_cam_b_wav,
            denby_dur - 0.45,
            bg_hex="#231c15",
            accent_hex="#e6a75c",
            title="DENBY · CAM B WIDE",
            subtitle="HOUSE A · WIDE ANGLE (SYNCED)",
            cam_badge="REC  B-CAM  HOUSE A",
            width=1280,
            height=720,
        )
        denby_cam_a_wav.unlink(missing_ok=True)
        denby_cam_b_wav.unlink(missing_ok=True)

        # 2. House B (Connor) — Separate House & Clock + Synced Studio Mic (0.28s offset)
        connor_dur = 18.2
        connor_master = _synth_voice_cadence(
            connor_dur,
            sr,
            base_freq=182.0,
            utterances=[(s, e, sd) for s, e, sd, _ in connor_segs],
            noise_level=0.0022,
            seed=22,
        )
        # Studio mic started 0.28s before Cam A (so Cam A is +0.28s, mic is -0.28s relative to Cam A)
        pad_samples = int(round(0.28 * sr))
        connor_mic_pcm = np.concatenate([np.zeros(pad_samples, dtype=np.float32), connor_master * 0.96])
        _write_wav(connor_mic, connor_mic_pcm, sr)

        connor_cam_wav = demo_dir / "_connor_cama_tmp.wav"
        connor_scratch = connor_master * 0.70 + rng.normal(0.0, 0.024, size=connor_master.size).astype(np.float32)
        _write_wav(connor_cam_wav, connor_scratch, sr)

        _render_studio_clip(
            connor_cam_a,
            connor_cam_wav,
            connor_dur,
            bg_hex="#121d1b",
            accent_hex="#3da58a",
            title="CONNOR · CAM A",
            subtitle="HOUSE B · REMOTE DESK SETUP",
            cam_badge="REC  A-CAM  HOUSE B",
        )
        connor_cam_wav.unlink(missing_ok=True)

        # 3. B-Roll & Music Bed
        _render_broll_clip(broll_mp4, duration=6.0)
        _write_wav(music_wav, _synth_music_bed(32.0, sr), sr)

    return {
        "denby_cam_a": {
            "path": denby_cam_a,
            "overrides": {"kind": "video", "role": "A-Cam", "speaker": "Denby", "location": "House A"},
            "segments": [SpeechSegment(start=s, end=e, text=t) for s, e, _, t in denby_segs],
        },
        "denby_cam_b": {
            "path": denby_cam_b,
            "overrides": {"kind": "video", "role": "B-Cam Wide", "speaker": "Denby", "location": "House A"},
            "segments": [],
        },
        "denby_lav": {
            "path": denby_lav,
            "overrides": {"kind": "audio", "role": "Lav Mic", "speaker": "Denby", "location": "House A"},
            "segments": [SpeechSegment(start=s, end=e, text=t) for s, e, _, t in denby_segs],
        },
        "connor_cam_a": {
            "path": connor_cam_a,
            "overrides": {"kind": "video", "role": "A-Cam", "speaker": "Connor", "location": "House B"},
            "segments": [SpeechSegment(start=s, end=e, text=t) for s, e, _, t in connor_segs],
        },
        "connor_mic": {
            "path": connor_mic,
            "overrides": {"kind": "audio", "role": "Studio Mic", "speaker": "Connor", "location": "House B"},
            "segments": [SpeechSegment(start=s + 0.28, end=e + 0.28, text=t) for s, e, _, t in connor_segs],
        },
        "broll": {
            "path": broll_mp4,
            "overrides": {"kind": "broll", "role": "B-Roll", "speaker": "", "location": "Studio"},
            "segments": [],
        },
        "music": {
            "path": music_wav,
            "overrides": {"kind": "music", "role": "Music Bed", "speaker": "", "location": ""},
            "segments": [],
        },
    }


def create_trades_demo_project(storage: StudioStorage) -> Project:
    """Create and assemble a complete real 'Hey, We're TRADES' project through the full engine."""
    specs = ensure_demo_media(storage.demo_dir)
    project = Project(
        name="TRADES — Hey, We're TRADES",
        description="Two-house remote intro with multi-cam rig, synced external mics, multiple takes, B-roll, and ducked music bed.",
        raw_script=TRADES_SCRIPT.strip(),
    )

    # 1. Probe all generated media files with FFprobe + waveform/VAD/thumbnails
    for item in specs.values():
        asset = probe_asset(item["path"], storage.cache_dir, overrides=item["overrides"])  # type: ignore[arg-type]
        segs = item["segments"]  # type: ignore[assignment]
        if segs:
            asset.speech_segments = segs
            asset.transcript = " ".join(s.text for s in segs)
        project.assets.append(asset)

    # 2. Run REAL acoustic cross-correlation sync clustering!
    project.sync_groups = cluster_and_sync_assets(project.assets)

    # 3. Parse the script & match takes across houses/rigs
    project.beats = parse_script(project.raw_script)
    match_takes_to_beats(project.beats, project.assets, project.sync_groups, prefer_external_audio=True)

    # 4. Assemble initial timeline & save revision v1
    project.timeline = assemble_timeline(project)
    storage.push_revision(
        project,
        label="v1 · Auto-Assembled Cut",
        summary=(
            f"Synced {len(project.sync_groups)} camera/mic rigs across House A & House B, "
            f"matched {len(project.beats)} script beats (auto-rejected stumbled take 1), "
            f"routed external mics, placed B-roll & ducked music bed."
        ),
        provider="engine",
    )
    return project
