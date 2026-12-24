"""Yapılandırma ve ortam değişkeni yardımcıları (Instagram Otomasyonu)."""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
ASSETS_DIR = ROOT / "assets"
OUTPUT_DIR = ROOT / "output"


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)-10s | %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path else ROOT / "config.yaml"
    if not cfg_path.exists():
        raise FileNotFoundError(f"Ayar dosyası bulunamadı: {cfg_path}")
    with cfg_path.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    return cfg


def env(name: str, default: str | None = None, required: bool = False) -> str | None:
    """Ortam değişkeni oku; required ise yokluğunda hata ver."""
    value = os.environ.get(name, default)
    if required and not value:
        raise RuntimeError(
            f"Zorunlu ortam değişkeni eksik: {name}. "
            "GitHub reposunda Settings > Secrets and variables > Actions bölümüne ekle."
        )
    return value


def tz_of(cfg: dict[str, Any]) -> ZoneInfo:
    return ZoneInfo((cfg.get("schedule") or {}).get("timezone", "Europe/Istanbul"))


def video_cfg(cfg: dict[str, Any], kind: str) -> dict[str, Any]:
    """Reels/Feed video ayarlarını döndür.

    Öncelik `video.<kind>` (yeni düzen); eski düz `<kind>:` yapısını da destekler.
    """
    nested = (cfg.get("video") or {}).get(kind)
    if isinstance(nested, dict):
        return nested
    flat = cfg.get(kind)
    if isinstance(flat, dict):
        return flat
    raise KeyError(f"config.yaml içinde '{kind}' video ayarları bulunamadı (video.{kind})")