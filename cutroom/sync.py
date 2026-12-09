"""Multi-session audio cross-correlation sync and camera/mic rig clustering.

Unlike a single-clock DJ set, scripted creator shoots often combine:
- Multiple cameras + external lav/podcast mics recorded together in the SAME session
- Separate recordings from different houses / days / takes that do NOT share a clock

This engine clusters clips with genuine acoustic correlation into SyncGroups with
sub-frame millisecond offsets, while keeping separate locations/takes independent.
"""
from __future__ import annotations

from pathlib import Path
import numpy as np
from scipy import signal

from cutroom.models import MediaAsset, SyncGroup, SyncGroupMember
from cutroom.probe import extract_mono_pcm


def _audio_envelope(pcm: np.ndarray, sample_rate: int = 4000, env_rate: int = 200) -> np.ndarray:
    """Compute zero-mean smoothed amplitude envelope for fast, robust correlation."""
    step = max(1, sample_rate // env_rate)
    n = pcm.size // step
    if n < 20:
        return np.zeros(0, dtype=np.float32)
    frames = pcm[: n * step].reshape(n, step)
    env = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    env = env - float(np.mean(env))
    std = float(np.std(env))
    if std < 1e-6:
        return np.zeros(0, dtype=np.float32)
    return (env / std).astype(np.float32)


def correlate_pair(
    pcm_a: np.ndarray,
    pcm_b: np.ndarray,
    sample_rate: int = 4000,
) -> tuple[float, float]:
    """Return (offset_sec, confidence) where B starts at `offset_sec` relative to A.

    A positive offset means B started AFTER A (so at A_time=t, B_time = t - offset_sec).
    """
    env_a = _audio_envelope(pcm_a, sample_rate=sample_rate, env_rate=200)
    env_b = _audio_envelope(pcm_b, sample_rate=sample_rate, env_rate=200)
    if env_a.size < 40 or env_b.size < 40:
        return 0.0, 0.0

    # Coarse correlation on 200 Hz envelope (5ms resolution)
    corr = signal.fftconvolve(env_a, env_b[::-1], mode="full")
    peak_idx = int(np.argmax(corr))
    lag_bins = peak_idx - (env_b.size - 1)
    coarse_offset = lag_bins / 200.0

    # Normalized peak prominence (z-score above sidelobes) to reject false matches across houses
    abs_corr = np.abs(corr)
    peak_val = float(corr[peak_idx])
    # Mask out a ±0.4s window around the peak when computing sidelobe statistics
    lo = max(0, peak_idx - 80)
    hi = min(corr.size, peak_idx + 80)
    mask = np.ones(corr.size, dtype=bool)
    mask[lo:hi] = False
    sidelobe_std = float(np.std(abs_corr[mask])) if np.any(mask) else 1.0
    z_score = peak_val / max(sidelobe_std, 1e-6)

    # Also compute Pearson correlation at the aligned overlap window
    overlap_a_start = max(0, lag_bins)
    overlap_b_start = max(0, -lag_bins)
    overlap_len = min(env_a.size - overlap_a_start, env_b.size - overlap_b_start)
    if overlap_len < 40:
        return 0.0, 0.0
    seg_a = env_a[overlap_a_start : overlap_a_start + overlap_len]
    seg_b = env_b[overlap_b_start : overlap_b_start + overlap_len]
    denom = float(np.linalg.norm(seg_a) * np.linalg.norm(seg_b))
    pearson = float(np.dot(seg_a, seg_b) / max(denom, 1e-6))

    # Fine refinement on raw PCM (±120ms window around coarse_offset) when match looks promising
    fine_offset = coarse_offset
    if pearson >= 0.42 and z_score >= 6.5:
        win = int(0.12 * sample_rate)
        center_lag = int(round(coarse_offset * sample_rate))
        # Compare up to 20s of overlap at raw sample rate
        a0 = max(0, center_lag)
        b0 = max(0, -center_lag)
        ov = min(pcm_a.size - a0, pcm_b.size - b0, sample_rate * 20)
        if ov > sample_rate * 1.5:
            sa = pcm_a[a0 : a0 + ov]
            sb = pcm_b[b0 : b0 + ov]
            sa = sa - float(np.mean(sa))
            sb = sb - float(np.mean(sb))
            # Band-limited cross-correlation inside small lag window
            full_c = signal.fftconvolve(sa, sb[::-1], mode="full")
            mid = sb.size - 1
            search_lo = max(0, mid - win)
            search_hi = min(full_c.size, mid + win + 1)
            local = full_c[search_lo:search_hi]
            if local.size:
                best_local = int(np.argmax(np.abs(local)))
                delta_samples = (search_lo + best_local) - mid
                fine_offset = coarse_offset + (delta_samples / sample_rate)

    # Combine Pearson + z-score into a calibrated 0..1 confidence
    confidence = 0.0
    if pearson > 0.35 and z_score > 5.5:
        confidence = min(0.99, max(0.0, (pearson * 0.72) + min(z_score / 25.0, 0.27)))

    return round(float(fine_offset), 4), round(float(confidence), 3)


def cluster_and_sync_assets(assets: list[MediaAsset], min_confidence: float = 0.52) -> list[SyncGroup]:
    """Automatically cluster simultaneously recorded cameras & mics into SyncGroups."""
    candidates = [a for a in assets if a.has_audio and a.kind in ("video", "audio") and a.duration >= 0.8]
    if not candidates:
        return []

    # Load 4 kHz mono PCM (up to 180s) for fast correlation
    pcms: dict[str, np.ndarray] = {}
    for asset in candidates:
        p = Path(asset.path)
        if p.exists():
            pcms[asset.id] = extract_mono_pcm(p, sample_rate=4000, max_seconds=min(asset.duration, 180.0))

    # Build pairwise edges where acoustic correlation exceeds threshold
    adj: dict[str, list[tuple[str, float, float]]] = {a.id: [] for a in candidates}
    n = len(candidates)
    for i in range(n):
        a = candidates[i]
        pcm_a = pcms.get(a.id)
        if pcm_a is None or pcm_a.size < 800:
            continue
        for j in range(i + 1, n):
            b = candidates[j]
            pcm_b = pcms.get(b.id)
            if pcm_b is None or pcm_b.size < 800:
                continue
            # If both assets have explicit DIFFERENT locations (e.g. House A vs House B), don't force cross-sync
            if a.location and b.location and a.location.lower() != b.location.lower():
                continue
            offset, conf = correlate_pair(pcm_a, pcm_b, sample_rate=4000)
            if conf >= min_confidence:
                adj[a.id].append((b.id, offset, conf))
                adj[b.id].append((a.id, -offset, conf))

    # Connected components -> SyncGroups (only keep multi-asset groups as SyncGroups)
    visited: set[str] = set()
    by_id = {a.id: a for a in candidates}
    groups: list[SyncGroup] = []

    # Clear previous sync info first
    for asset in assets:
        asset.sync_group_id = None
        asset.sync_offset_sec = 0.0
        asset.sync_confidence = 0.0

    group_idx = 1
    for asset in candidates:
        if asset.id in visited:
            continue
        # BFS to gather connected component and accumulate offsets relative to root
        comp_offsets: dict[str, tuple[float, float]] = {asset.id: (0.0, 1.0)}
        queue = [asset.id]
        visited.add(asset.id)
        while queue:
            cur = queue.pop(0)
            cur_off, _ = comp_offsets[cur]
            for nxt, rel_off, conf in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    comp_offsets[nxt] = (round(cur_off + rel_off, 4), conf)
                    queue.append(nxt)

        if len(comp_offsets) < 2:
            continue

        comp_assets = [by_id[aid] for aid in comp_offsets]
        # Pick primary video camera as group master (longest A-Cam, or longest video)
        videos = [a for a in comp_assets if a.has_video]
        master = (
            max(videos, key=lambda x: (1 if "a-cam" in x.role.lower() else 0, x.duration))
            if videos
            else max(comp_assets, key=lambda x: x.duration)
        )
        # Pick best audio master: prefer dedicated audio file (lav/studio mic) with highest SNR
        audio_only = [a for a in comp_assets if a.kind == "audio"]
        audio_master = (
            max(audio_only, key=lambda x: (x.snr_db, x.duration))
            if audio_only
            else max(comp_assets, key=lambda x: (x.snr_db, x.duration))
        )

        # Re-normalize offsets so master has offset 0.0
        master_off = comp_offsets[master.id][0]
        members: list[SyncGroupMember] = []
        for a in comp_assets:
            off = round(comp_offsets[a.id][0] - master_off, 4)
            conf = 1.0 if a.id == master.id else comp_offsets[a.id][1]
            members.append(
                SyncGroupMember(
                    asset_id=a.id,
                    offset_sec=off,
                    confidence=conf,
                    is_audio_master=(a.id == audio_master.id),
                    is_primary_cam=(a.id == master.id),
                )
            )

        speaker = next((a.speaker for a in comp_assets if a.speaker), "")
        location = next((a.location for a in comp_assets if a.location), "")
        label_parts = [p for p in (speaker, location) if p]
        group_name = f"{' · '.join(label_parts)} Rig" if label_parts else f"Sync Group {group_idx}"
        group_idx += 1

        grp = SyncGroup(
            name=group_name,
            location=location,
            speaker=speaker,
            master_asset_id=master.id,
            audio_master_id=audio_master.id,
            members=members,
        )
        groups.append(grp)

        for mem in members:
            target = by_id[mem.asset_id]
            target.sync_group_id = grp.id
            target.sync_offset_sec = mem.offset_sec
            target.sync_confidence = mem.confidence

    return groups
