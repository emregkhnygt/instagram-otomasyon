"""Seslendirme sonrası işleme — kuru TTS hissini kırar.

Zincir: yüksek geçiren filtre -> sıcaklık EQ'su -> sertlik kesme ->
parlaklık -> kompresör -> çok hafif oda -> limiter.

Hepsi ffmpeg'in yerleşik filtreleri: ücretsiz, ek dosya yok.
Süre değişmez, altyazı senkronu bozulmaz.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)


def apply_voice_fx(in_path: Path, out_path: Path, cfg: dict) -> Path:
    fx = cfg.get("voice_fx", {})
    if not fx.get("enabled", True):
        return in_path

    warmth = float(fx.get("warmth_db", 2.2))
    presence = float(fx.get("presence_db", 1.2))
    deess = float(fx.get("deess_db", -1.8))
    room = float(fx.get("room", 0.05))

    chain = [
        "highpass=f=70",
        f"equalizer=f=180:t=q:w=0.9:g={warmth}",
        f"equalizer=f=3200:t=q:w=2.2:g={deess}",
        f"equalizer=f=7000:t=q:w=2.0:g={presence}",
        "acompressor=threshold=-20dB:ratio=3:attack=12:release=160:makeup=1.5",
    ]
    if room > 0.001:
        chain.append(f"aecho=0.8:0.85:24:0.{int(room * 100):02d}")
    chain.append("alimiter=limit=0.95")

    try:
        result = subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(in_path),
                "-af", ",".join(chain),
                "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
                str(out_path),
            ],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr[-500:])
        return out_path
    except Exception as exc:  # noqa: BLE001
        log.warning("Ses işleme uygulanamadı, ham ses kullanılıyor: %s", exc)
        return in_path