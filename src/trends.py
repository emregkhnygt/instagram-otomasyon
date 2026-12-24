"""Güncel trend sinyalleri — tamamı ücretsiz ve anahtarsız kaynaklar.

Kaynaklar:
  * Google Trends (Türkiye günlük arama trendleri, RSS)
  * Google Haberler (Türkiye manşetleri, RSS)
  * Wikipedia (Türkçe en çok okunan maddeler, resmi API)

Hiçbiri API anahtarı istemez. Kaynaklardan biri veya hepsi çökerse
sistem sessizce diğerlerine / önbellekteki son trendlere düşer.

Komut satırından:
    python -m src.trends --out state/trends.json
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from .config import STATE_DIR

log = logging.getLogger(__name__)

TRENDS_CACHE = STATE_DIR / "trends.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.6"}

GOOGLE_TRENDS_RSS = "https://trends.google.com/trending/rss"
GOOGLE_NEWS_RSS = "https://news.google.com/rss"
WIKI_TOP_URL = (
    "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
    "{lang}.wikipedia/all-access/{year}/{month}/{day}"
)

WIKI_SKIP = {"anasayfa", "ana sayfa", "main page", "özel:ara", "special:search"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_rss(xml_bytes: bytes, source: str, max_items: int) -> list[dict[str, str]]:
    """RSS/Atom baytlarından başlıkları çıkar."""
    root = ET.fromstring(xml_bytes)
    items: list[dict[str, str]] = []
    for element in root.iter():
        if _local(element.tag) != "item":
            continue
        title = ""
        meta = ""
        for child in element:
            name = _local(child.tag)
            if name == "title" and not title:
                title = (child.text or "").strip()
            elif name == "approx_traffic" and not meta:
                meta = (child.text or "").strip()
        if title:
            items.append({"title": title, "source": source, "meta": meta})
        if len(items) >= max_items:
            break
    return items


def fetch_google_trends(geo: str = "TR", max_items: int = 15, timeout: float = 15.0) -> list[dict[str, str]]:
    """Türkiye'nin günlük Google arama trendleri."""
    resp = requests.get(
        GOOGLE_TRENDS_RSS,
        params={"geo": geo},
        headers=HEADERS,
        timeout=timeout,
    )
    resp.raise_for_status()
    return _parse_rss(resp.content, "google_trends", max_items)


def fetch_google_news(
    language: str = "tr-TR",
    max_items: int = 15,
    timeout: float = 15.0,
) -> list[dict[str, str]]:
    """Türkiye Google Haberler manşetleri."""
    lang_code, _, region = language.partition("-")
    region = region or "TR"
    resp = requests.get(
        GOOGLE_NEWS_RSS,
        params={"hl": lang_code, "gl": region, "ceid": f"{region}:{lang_code}"},
        headers=HEADERS,
        timeout=timeout,
    )
    resp.raise_for_status()
    items = _parse_rss(resp.content, "google_news", max_items + 5)
    cleaned: list[dict[str, str]] = []
    for item in items:
        title = item["title"]
        # Bazı başlıklar "Başlık - Kaynak" biçiminde gelir; kaynağı kırp
        title = re.sub(r"\s+-\s+[^-]{2,30}$", "", title).strip()
        if len(title) < 18:
            continue
        cleaned.append({"title": title, "source": "google_news", "meta": ""})
        if len(cleaned) >= max_items:
            break
    return cleaned


def fetch_wikipedia_top(language: str = "tr", max_items: int = 12, timeout: float = 15.0) -> list[dict[str, str]]:
    """Türkçe Wikipedia'da son gün en çok okunan maddeler."""
    for days_back in (1, 2):
        day = datetime.now(timezone.utc) - timedelta(days=days_back)
        url = WIKI_TOP_URL.format(
            lang=language,
            year=day.strftime("%Y"),
            month=day.strftime("%m"),
            day=day.strftime("%d"),
        )
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            articles = resp.json()["items"][0]["articles"]
        except Exception as exc:  # noqa: BLE001
            log.warning("Wikipedia istatistikleri alınamadı (%s): %s", day.date(), exc)
            continue

        items: list[dict[str, str]] = []
        for article in articles:
            raw = str(article.get("article") or "").strip()
            if not raw or ":" in raw:
                continue
            title = raw.replace("_", " ").strip()
            if not title or title.lower() in WIKI_SKIP:
                continue
            views = int(article.get("views") or 0)
            items.append(
                {
                    "title": title,
                    "source": "wikipedia",
                    "meta": f"{views:,}".replace(",", ".") + " görüntülenme",
                }
            )
            if len(items) >= max_items:
                break
        if items:
            return items
    return []


def fetch_trends(cfg: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Tüm kaynaklardan trend sinyallerini topla; gerekirse önbelleğe düş.

    Dönüş: [{"title": ..., "source": "google_trends|google_news|wikipedia", "meta": ...}]
    """
    cfg = cfg or {}
    tcfg = cfg.get("trends", {}) or {}
    geo = str(tcfg.get("geo", "TR") or "TR")
    language = str(cfg.get("account", {}).get("language", "tr-TR") or "tr-TR")
    wiki_lang = str(tcfg.get("wiki_language") or language.split("-")[0] or "tr")
    max_signals = int(tcfg.get("max_signals", 30) or 30)
    sources = list(tcfg.get("sources") or ["google_trends", "google_news", "wikipedia"])

    fetchers: dict[str, Callable[[], list[dict[str, str]]]] = {
        "google_trends": lambda: fetch_google_trends(geo=geo),
        "google_news": lambda: fetch_google_news(language=language),
        "wikipedia": lambda: fetch_wikipedia_top(language=wiki_lang),
    }

    results: dict[str, list[dict[str, str]]] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(sources))) as pool:
        futures = {}
        for name in sources:
            func = fetchers.get(name)
            if func:
                futures[name] = pool.submit(func)
        for name, future in futures.items():
            try:
                results[name] = future.result(timeout=25)
            except Exception as exc:  # noqa: BLE001
                log.warning("Trend kaynağı '%s' başarısız: %s", name, exc)
                results[name] = []

    signals: list[dict[str, str]] = []
    seen: set[str] = set()
    for name in sources:
        for item in results.get(name, []):
            title = (item.get("title") or "").strip()
            key = _norm(title)
            if not title or key in seen:
                continue
            seen.add(key)
            signals.append(
                {
                    "title": title,
                    "source": item.get("source") or name,
                    "meta": (item.get("meta") or "").strip(),
                }
            )
            if len(signals) >= max_signals:
                break
        if len(signals) >= max_signals:
            break

    if signals:
        save_trends(signals, geo=geo)
    else:
        cached = load_cached_trends(max_age_hours=36)
        if cached:
            log.warning("Canlı trend alınamadı; son kayıtlı trendler kullanılıyor (%d sinyal)", len(cached))
            signals = cached[:max_signals]
    return signals


def save_trends(
    signals: list[dict[str, str]],
    geo: str = "TR",
    path: Path | None = None,
) -> Path:
    """Trend sinyallerini state/trends.json dosyasına yaz (panel de buradan okur)."""
    out_path = Path(path) if path else TRENDS_CACHE
    payload = {
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "geo": geo,
        "signals": signals,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def load_cached_trends(max_age_hours: float = 36.0, path: Path | None = None) -> list[dict[str, str]]:
    """Son kayıtlı trendleri, yaşı sınırın altındaysa döndür."""
    cache_path = Path(path) if path else TRENDS_CACHE
    if not cache_path.exists():
        return []
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        fetched_at = datetime.fromisoformat(str(data.get("fetched_at", "")).replace("Z", "+00:00"))
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - fetched_at).total_seconds() / 3600
        if age_hours > max_age_hours:
            return []
        signals = data.get("signals") or []
        return [
            {
                "title": str(item.get("title") or "").strip(),
                "source": str(item.get("source") or ""),
                "meta": str(item.get("meta") or ""),
            }
            for item in signals
            if str(item.get("title") or "").strip()
        ]
    except Exception as exc:  # noqa: BLE001
        log.warning("Trend önbelleği okunamadı: %s", exc)
        return []


def main(argv: list[str] | None = None) -> int:
    from .config import load_config, setup_logging

    parser = argparse.ArgumentParser(description="Güncel trend sinyallerini çek")
    parser.add_argument("--out", default=None, help="JSON çıktı dosyası (ör. state/trends.json)")
    parser.add_argument("--geo", default=None, help="Google Trends bölgesi (varsayılan TR)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    cfg = load_config()
    if args.geo:
        cfg.setdefault("trends", {})["geo"] = args.geo

    signals = fetch_trends(cfg)
    if not signals:
        log.error("Hiçbir kaynaktan trend alınamadı.")
        return 1

    if args.out:
        out_path = Path(args.out)
        save_trends(signals, geo=str(cfg.get("trends", {}).get("geo", "TR")), path=out_path)
        log.info("Trendler yazıldı: %s (%d sinyal)", out_path, len(signals))

    source_labels = {
        "google_trends": "Google Trends",
        "google_news": "Google Haberler",
        "wikipedia": "Wikipedia",
    }
    for index, item in enumerate(signals, 1):
        label = source_labels.get(item.get("source", ""), item.get("source", ""))
        meta = f" — {item['meta']}" if item.get("meta") else ""
        print(f"{index:2d}. [{label}] {item['title']}{meta}")
    return 0


if __name__ == "__main__":
    sys.exit(main())