"""Calibrated film and studio color looks shared by the live preview and FFmpeg renderer."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ColorLook:
    id: str
    name: str
    description: str
    ffmpeg_filter: str
    css_filter: str
    swatch: tuple[str, str]


LOOKS: dict[str, ColorLook] = {
    "natural": ColorLook(
        id="natural",
        name="Natural",
        description="Clean calibrated camera color with neutral contrast.",
        ffmpeg_filter="",
        css_filter="none",
        swatch=("#3a3e45", "#c8ccd4"),
    ),
    "studio_crisp": ColorLook(
        id="studio_crisp",
        name="Studio Crisp",
        description="Subtle micro-contrast and clean highlight roll-off for talking heads.",
        ffmpeg_filter="eq=contrast=1.08:saturation=1.06:brightness=0.01,unsharp=3:3:0.35:3:3:0.0",
        css_filter="contrast(1.08) saturate(1.06) brightness(1.02)",
        swatch=("#273038", "#dfe7ee"),
    ),
    "film_warm": ColorLook(
        id="film_warm",
        name="Kodak Warm",
        description="Golden skin tones, warm highlights, and gentle shadow lift.",
        ffmpeg_filter="eq=contrast=1.06:saturation=1.10:gamma_r=1.04:gamma_b=0.95,curves=m='0/0.03 0.5/0.51 1/0.98'",
        css_filter="contrast(1.06) saturate(1.1) sepia(0.14) brightness(1.02)",
        swatch=("#5e3c24", "#e8c49a"),
    ),
    "cool_slate": ColorLook(
        id="cool_slate",
        name="Cool Slate",
        description="Clean modern cinema shadows with restrained saturation.",
        ffmpeg_filter="eq=contrast=1.09:saturation=0.92:gamma_r=0.96:gamma_b=1.05",
        css_filter="contrast(1.09) saturate(0.92) hue-rotate(-6deg)",
        swatch=("#213242", "#9ec0d9"),
    ),
    "vintage_16mm": ColorLook(
        id="vintage_16mm",
        name="16mm Editorial",
        description="Faded blacks, muted warm palette, and subtle analog grain.",
        ffmpeg_filter="eq=contrast=0.96:saturation=0.84:brightness=0.02:gamma_r=1.05:gamma_b=0.93,curves=m='0/0.06 0.5/0.5 1/0.94',noise=alls=5:allf=t",
        css_filter="contrast(0.95) saturate(0.84) sepia(0.22) brightness(1.04)",
        swatch=("#544533", "#d4bf9d"),
    ),
    "vivid_social": ColorLook(
        id="vivid_social",
        name="Vivid Social",
        description="Punchy contrast and vibrant color tuned for Reels and Shorts.",
        ffmpeg_filter="eq=contrast=1.13:saturation=1.22:brightness=0.015",
        css_filter="contrast(1.13) saturate(1.22) brightness(1.02)",
        swatch=("#8f3422", "#f5a264"),
    ),
    "editorial_mono": ColorLook(
        id="editorial_mono",
        name="Editorial Mono",
        description="High-contrast silver gelatin black and white.",
        ffmpeg_filter="hue=s=0,eq=contrast=1.20:brightness=-0.01,curves=m='0/0.02 0.25/0.20 0.75/0.80 1/0.99'",
        css_filter="grayscale(1) contrast(1.20) brightness(0.99)",
        swatch=("#1a1a1c", "#dcdce0"),
    ),
}


def list_looks() -> list[dict[str, object]]:
    return [
        {
            "id": lk.id,
            "name": lk.name,
            "description": lk.description,
            "css_filter": lk.css_filter,
            "swatch": list(lk.swatch),
        }
        for lk in LOOKS.values()
    ]


def get_look(look_id: str | None) -> ColorLook:
    if not look_id or look_id not in LOOKS:
        return LOOKS["natural"]
    return LOOKS[look_id]
