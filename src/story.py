"""Hikâye serisi devamlılığı — bölümler arası hafıza.

state/stories.json (bulutta, repoda) tüm serileri tutar:
  * seri öncülü, karakterler, dünya kuralları
  * her bölümün özeti, kapanış kancası ve süreklilik notları

Yeni bölüm yazılırken LLM'e önceki bölümlerin özetleri, karakterler ve
kurallar verilir; böylece kullanıcı bir şey söylemeden hikâye kaldığı
yerden devam eder ve çelişki oluşmaz.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import STATE_DIR

log = logging.getLogger(__name__)

STORIES_FILE = STATE_DIR / "stories.json"

_TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify(text: str, limit: int = 40) -> str:
    cleaned = unicodedata.normalize("NFKD", (text or "").translate(_TR_MAP))
    cleaned = cleaned.encode("ascii", "ignore").decode("ascii").lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    return cleaned[:limit].strip("-") or "hikaye"


def default_state() -> dict[str, Any]:
    return {"stories": []}


def load_stories(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else STORIES_FILE
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("stories"), list):
                return data
        except Exception as exc:  # noqa: BLE001
            log.warning("stories.json okunamadı, sıfırlanıyor: %s", exc)
    return default_state()


def save_stories(data: dict[str, Any], path: Path | None = None) -> Path:
    target = Path(path) if path else STORIES_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def list_stories(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (data or {}).get("stories", []) if isinstance(s, dict)]


def find_series(data: dict[str, Any], series_id: str | None) -> dict[str, Any] | None:
    wanted = (series_id or "").strip()
    if not wanted:
        return None
    for series in list_stories(data):
        if str(series.get("id") or "") == wanted:
            return series
    return None


def latest_series(data: dict[str, Any]) -> dict[str, Any] | None:
    stories = list_stories(data)
    if not stories:
        return None
    return max(
        stories,
        key=lambda s: (str(s.get("updated_at") or s.get("created_at") or ""), len(s.get("episodes") or [])),
    )


def next_episode_number(series: dict[str, Any]) -> int:
    numbers = []
    for ep in series.get("episodes") or []:
        try:
            numbers.append(int(ep.get("number") or 0))
        except (TypeError, ValueError):
            continue
    return (max(numbers) if numbers else 0) + 1


def new_series(
    premise: str,
    data: dict[str, Any] | None = None,
    kind: str = "reels",
    title: str | None = None,
) -> dict[str, Any]:
    """Yeni bir hikâye serisi kaydı üret (data verilirse kimliği benzersizleştir)."""
    now = _now()
    stamp = datetime.now(timezone.utc).strftime("%y%m%d%H%M%S")
    base = f"{slugify(premise or title or 'hikaye', 32)}-{stamp}"
    series_id = base
    if data is not None:
        suffix = 2
        while find_series(data, series_id) is not None:
            series_id = f"{base}-{suffix}"
            suffix += 1
    return {
        "id": series_id,
        "title": (title or "").strip(),
        "premise": (premise or "").strip(),
        "first_kind": kind,
        "characters": [],
        "world_facts": [],
        "episodes": [],
        "created_at": now,
        "updated_at": now,
    }


def _merge_characters(existing: Any, new: Any, limit: int = 12) -> list[dict[str, str]]:
    merged: dict[str, dict[str, str]] = {}
    order: list[str] = []
    for item in list(existing or []) + list(new or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key not in merged:
            merged[key] = {"name": name}
            order.append(key)
        for field in ("role", "trait"):
            value = str(item.get(field) or "").strip()
            if value:
                merged[key][field] = value
    return [merged[key] for key in order][:limit]


def _unique_strings(items: Any, limit: int = 25) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items or []:
        text = re.sub(r"\s+", " ", str(item or "")).strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(text[:300])
        if len(result) >= limit:
            break
    return result


def story_context(series: dict[str, Any], directive: str = "") -> dict[str, Any]:
    """LLM'e verilecek hikâye bağlamı (önceki bölümler, karakterler, kurallar)."""
    episodes = sorted(
        [e for e in (series.get("episodes") or []) if isinstance(e, dict)],
        key=lambda e: int(e.get("number") or 0),
    )
    recent = episodes[-3:]
    continuity: list[str] = []
    for ep in episodes:
        for note in ep.get("continuity_notes") or []:
            continuity.append(str(note))

    last = episodes[-1] if episodes else None
    return {
        "series_id": series.get("id"),
        "series_title": str(series.get("title") or series.get("premise") or "").strip(),
        "premise": str(series.get("premise") or "").strip(),
        "characters": list(series.get("characters") or []),
        "world_facts": list(series.get("world_facts") or []),
        "episode_number": next_episode_number(series),
        "episodes": [
            {
                "number": ep.get("number"),
                "title": ep.get("title"),
                "kind": ep.get("kind"),
                "summary": ep.get("summary"),
                "ending_hook": ep.get("ending_hook"),
            }
            for ep in recent
        ],
        "last_episode": (
            {
                "number": last.get("number"),
                "title": last.get("title"),
                "summary": last.get("summary"),
                "ending_hook": last.get("ending_hook"),
                "continuity_notes": list(last.get("continuity_notes") or []),
            }
            if last
            else None
        ),
        "continuity_notes": _unique_strings(continuity, 12),
        "directive": (directive or "").strip(),
        "new_series": len(episodes) == 0,
    }


def record_episode(
    series: dict[str, Any],
    story_meta: dict[str, Any] | None,
    *,
    kind: str,
    topic: str,
    title: str,
    video_id: str | None = None,
    publish_at_utc: str | None = None,
    status: str = "uploaded",
    archive_path: str | None = None,
    duration_seconds: float | None = None,
    description: str = "",
) -> dict[str, Any]:
    """Bölümü seriye işle; karakter ve dünya bilgisini güncelle."""
    meta = story_meta if isinstance(story_meta, dict) else {}
    series_title = str(meta.get("series_title") or "").strip()
    if not series_title and not str(series.get("title") or "").strip():
        series_title = (series.get("premise") or title or "Hikâye")[:70]
    if series_title:
        series["title"] = series_title[:80]

    number = next_episode_number(series)
    episode_title = str(meta.get("episode_title") or title or "").strip() or f"Bölüm {number}"
    summary = str(meta.get("summary") or description or "").strip()
    episode = {
        "number": number,
        "kind": kind,
        "title": episode_title[:110],
        "topic": topic,
        "summary": summary[:600],
        "recap": str(meta.get("recap") or "").strip()[:600],
        "ending_hook": str(meta.get("ending_hook") or "").strip()[:400],
        "continuity_notes": _unique_strings(meta.get("continuity_notes"), 8),
        "characters": _merge_characters([], meta.get("characters"), 12),
        "world_facts": _unique_strings(meta.get("world_facts"), 12),
        "video_id": video_id,
        "publish_at_utc": publish_at_utc,
        "status": status,
        "archive_path": archive_path,
        "duration_seconds": duration_seconds,
        "created_at": _now(),
    }
    series["characters"] = _merge_characters(series.get("characters"), meta.get("characters"))
    series["world_facts"] = _unique_strings(
        list(series.get("world_facts") or []) + list(meta.get("world_facts") or []), 25
    )
    if not str(series.get("premise") or "").strip():
        series["premise"] = str(meta.get("premise") or meta.get("recap") or summary or topic).strip()[:400]
    series.setdefault("episodes", []).append(episode)
    series["updated_at"] = _now()
    return episode