"""Durum yönetimi: konu kuyruğu ve üretim geçmişi.

state/history.json dosyası repoya commit edilir; böylece her Actions
çalışması nereden devam edeceğini bilir.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .config import ROOT, STATE_DIR

log = logging.getLogger(__name__)

HISTORY_FILE = STATE_DIR / "history.json"
TOPICS_FILE = ROOT / "topics.yaml"


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def load_state() -> dict[str, Any]:
    if HISTORY_FILE.exists():
        try:
            return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            log.warning("history.json okunamadı, sıfırlanıyor: %s", exc)
    return {"used_topics": [], "videos": []}


def save_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def load_topic_queue() -> list[str]:
    if not TOPICS_FILE.exists():
        return []
    data = yaml.safe_load(TOPICS_FILE.read_text(encoding="utf-8")) or {}
    return [str(t).strip() for t in (data.get("topics") or []) if str(t).strip()]


def next_topic(state: dict[str, Any]) -> str | None:
    """Kuyruktan kullanılmamış ilk konuyu döndür."""
    used = {_norm(t) for t in state.get("used_topics", [])}
    for topic in load_topic_queue():
        if _norm(topic) not in used:
            return topic
    return None


def mark_topic(state: dict[str, Any], topic: str) -> None:
    state.setdefault("used_topics", []).append(topic)


def record_video(state: dict[str, Any], record: dict[str, Any]) -> None:
    record = dict(record)
    record.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    state.setdefault("videos", []).append(record)
    # Geçmişi şişirmemek için son 500 kaydı tut
    if len(state["videos"]) > 500:
        state["videos"] = state["videos"][-500:]


def remaining_topics(state: dict[str, Any]) -> int:
    used = {_norm(t) for t in state.get("used_topics", [])}
    return sum(1 for t in load_topic_queue() if _norm(t) not in used)


def recent_topics(state: dict[str, Any], limit: int = 30) -> list[str]:
    """Son üretilen konu ve başlıkları (eskiden yeniye) döndür; tekrarı önlemek için."""
    items: list[str] = []
    for video in state.get("videos", []):
        if not isinstance(video, dict):
            continue
        for key in ("topic", "title"):
            value = str(video.get(key) or "").strip()
            if value:
                items.append(value)
    for topic in state.get("used_topics", []):
        value = str(topic or "").strip()
        if value:
            items.append(value)

    unique_reversed: list[str] = []
    seen: set[str] = set()
    for value in reversed(items):
        key = _norm(value)
        if key in seen:
            continue
        seen.add(key)
        unique_reversed.append(value)
    unique_reversed.reverse()
    return unique_reversed[-limit:] if limit > 0 else []