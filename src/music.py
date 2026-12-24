"""Müzik yatağı.

assets/music/ klasöründe telifsiz parça varsa onu döngüye alır.
Yoksa ffmpeg'in sentez yetenekleriyle yumuşak bir ambient yatak üretir —
telif riski sıfır, ek dosya gerekmez.
"""

from __future__ import annotations

import logging
import random
import subprocess
from pathlib import Path

from .config import ASSETS_DIR

log = logging.getLogger(__name__)

AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}

# Açık beşli akor (A2 - E3 - A3 - E4), yavaş tremolo ile nefes alan bir yatak
AMBIENT_EXPR = (
    "0.10*sin(2*PI*110*t)"
    "+0.07*sin(2*PI*164.81*t)*(0.55+0.45*sin(2*PI*0.07*t))"
    "+0.05*sin(2*PI*220*t)*(0.55+0.45*sin(2*PI*0.11*t))"
    "+0.03*sin(2*PI*329.63*t)*(0.5+0.5*sin(2*PI*0.05*t))"
)


def _run(cmd: list[str]) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg (müzik) hatası:\n{result.stderr[-1500:]}")


def build_music(duration: float, out_path: Path) -> Path:
    """Belirtilen sürede bir müzik dosyası hazırla."""
    duration = max(1.0, duration)
    music_dir = ASSETS_DIR / "music"
    tracks: list[Path] = []
    if music_dir.exists():
        tracks = [p for p in sorted(music_dir.iterdir()) if p.suffix.lower() in AUDIO_EXT]

    if tracks:
        track = random.choice(tracks)
        log.info("Müzik: %s", track.name)
        _run(
            [
                "ffmpeg", "-y",
                "-stream_loop", "-1", "-i", str(track),
                "-t", f"{duration:.2f}",
                "-af", f"atrim=0:{duration:.2f},aresample=44100,afade=t=in:st=0:d=1.5,"
                       f"afade=t=out:st={max(0.0, duration - 2.5):.2f}:d=2.5",
                "-c:a", "pcm_s16le", "-ac", "2",
                str(out_path),
            ]
        )
        return out_path

    log.info("Müzik dosyası yok, ambient yatak sentezleniyor")
    fade_out_start = max(0.0, duration - 3.0)
    _run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi",
            "-i", f"aevalsrc={AMBIENT_EXPR}:s=44100:d={duration:.2f}",
            "-af",
            "lowpass=f=1100,"
            "aecho=0.8:0.9:420|760:0.28|0.18,"
            "volume=0.9,"
            f"afade=t=in:st=0:d=2.5,afade=t=out:st={fade_out_start:.2f}:d=3.0",
            "-c:a", "pcm_s16le", "-ac", "2",
            str(out_path),
        ]
    )
    return out_path