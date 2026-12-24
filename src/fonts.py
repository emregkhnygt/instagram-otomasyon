"""Yazı tipi keşfi — Linux (GitHub Actions) ve Windows'ta çalışır."""

from __future__ import annotations

import logging
from pathlib import Path

from .config import ASSETS_DIR, ROOT

log = logging.getLogger(__name__)

CANDIDATES = [
    ASSETS_DIR / "fonts" / "bold.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    Path("C:/Windows/Fonts/arialbd.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
    Path("C:/Windows/Fonts/segoeuib.ttf"),
    Path("C:/Windows/Fonts/calibrib.ttf"),
]

_cache: dict[str, Path] = {}


def find_font(bold: bool = True) -> Path:
    """Kullanılabilir ilk yazı tipi dosyasını döndür."""
    key = "bold" if bold else "regular"
    if key in _cache:
        return _cache[key]

    # assets/fonts içindeki herhangi bir ttf'i de kabul et
    local = sorted((ASSETS_DIR / "fonts").glob("*.ttf")) if (ASSETS_DIR / "fonts").exists() else []
    pool = local + CANDIDATES

    for candidate in pool:
        try:
            if candidate.exists():
                _cache[key] = candidate
                return candidate
        except OSError:
            continue

    raise RuntimeError(
        "Sistemde uygun yazı tipi bulunamadı. "
        f"assets/fonts/ klasörüne bir .ttf koy ({ASSETS_DIR / 'fonts'})."
    )


def font_family_name() -> str:
    """ASS altyazıları için kullanılacak yazı tipi ailesi adı."""
    path = find_font()
    name = path.stem.lower()
    if "dejavu" in name:
        return "DejaVu Sans"
    if "liberation" in name:
        return "Liberation Sans"
    if "noto" in name:
        return "Noto Sans"
    if "segoe" in name:
        return "Segoe UI"
    if "calibri" in name:
        return "Calibri"
    return "Arial"


def ensure_dirs() -> None:
    (ROOT / "output").mkdir(exist_ok=True)
    (ASSETS_DIR / "music").mkdir(parents=True, exist_ok=True)
    (ASSETS_DIR / "fonts").mkdir(parents=True, exist_ok=True)