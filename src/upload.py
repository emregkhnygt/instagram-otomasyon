"""Instagram Graph API yükleme.

Akış (resumable upload; videonun internette ayrı bir adresi olması gerekmez):
  1. POST /{ig-user-id}/media (upload_type=resumable) → media container oluştur
  2. POST rupload.facebook.com/ig-api-upload/{container-id} → MP4'ü doğrudan gönder
  3. Container FINISHED olana kadar bekle
  4. POST /{ig-user-id}/media_publish → container'ı yayınla

1. ya da 2. adım kabul edilmezse video, GitHub'daki taslak bir release'ten alınan kısa
ömürlü adresle (video_url) çektirilir ve taslak hemen silinir.

INSTAGRAM_VIDEO_URL tanımlıysa 2. adım atlanır, Instagram videoyu o adresten çeker.
Adres sabit olduğu için her çalışmada güncel videoyu göstermelidir; normalde boş bırak.

Zorunlu ortam değişkenleri:
  INSTAGRAM_ACCESS_TOKEN  — Instagram Graph API erişim token'ı
  INSTAGRAM_ACCOUNT_ID    — Instagram business/creator hesabı ID'si
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

HASHTAG_RE = re.compile(r"#[\wçğıöşüÇĞİÖŞÜ]+")

DEFAULT_HASHTAGS = ["#keşfet", "#ilginç", "#bilgi", "#merak", "#reels"]
DEFAULT_FICTION_DISCLAIMER = "Bu video hayal ürünü bir kurgudur; gerçek olay, kişi ve kurumlarla ilgisi yoktur."

GRAPH_VERSION = "v25.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"
RUPLOAD_BASE = f"https://rupload.facebook.com/ig-api-upload/{GRAPH_VERSION}"
GITHUB_API = "https://api.github.com"


def _clip_title(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip(" :•-–—,.;") + "…"


def _compose_story_title(story: dict[str, Any], episode_title: str, budget: int) -> str:
    """Hikâye bölümü başlığı: 'Seri Adı • Bölüm N: Bölüm Başlığı' (bütçeye sığdırılır)."""
    series_title = " ".join(str(story.get("series_title") or "").split())
    try:
        ep_no = int(story.get("episode_number") or 1)
    except (TypeError, ValueError):
        ep_no = 1
    ep = " ".join(str(episode_title or "").split()) or f"Bölüm {ep_no}"
    suffix = f" • Bölüm {ep_no}"
    if series_title and series_title.lower() not in ep.lower():
        prefix = f"{series_title}{suffix}: "
        room = budget - len(prefix)
        if room >= 14:
            return prefix + _clip_title(ep, room)
        return _clip_title(f"{series_title}{suffix}", budget)
    if f"bölüm {ep_no}" not in ep.lower():
        room = budget - len(suffix)
        if room >= 14:
            return _clip_title(ep, room) + suffix
        return _clip_title(ep, budget)
    return _clip_title(ep, budget)


def _clean_hashtag(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[^\w#çğıöşüÇĞİÖŞÜ]", "", text)
    text = text.lstrip("#")
    if not text:
        return ""
    return "#" + text.replace("İ", "i").replace("I", "ı").lower()


def build_hashtags(script: dict[str, Any], kind: str, cfg: dict[str, Any]) -> list[str]:
    """Açıklama sonuna eklenecek hashtag listesini oluştur.

    Instagram'da hashtag'ler açıklamanın sonuna veya ilk yoruma eklenir.
    İlk birkaç hashtag vurgulanır.
    """
    upload_cfg = cfg.get("upload", {}) or {}
    try:
        max_tags = max(5, int(upload_cfg.get("max_hashtags", 10)))
    except (TypeError, ValueError):
        max_tags = 10
    defaults = upload_cfg.get("default_hashtags") or DEFAULT_HASHTAGS

    topic_tags: list[str] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        hashtag = _clean_hashtag(raw)
        if not hashtag or hashtag == "#reels":
            return
        if hashtag not in seen:
            seen.add(hashtag)
            topic_tags.append(hashtag)

    raw_tags = script.get("hashtags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    for item in raw_tags:
        current = ""
        for token in re.split(r"[\s,;]+", str(item or "").strip()):
            if not token:
                continue
            if token.startswith("#"):
                if current:
                    add(current)
                current = token
            elif current:
                current += token
            else:
                current = "#" + token
        if current:
            add(current)
    for leftover in HASHTAG_RE.findall(str(script.get("description") or "")):
        add(leftover)

    topic_tags = topic_tags[: max(3, max_tags - 3)]

    if kind == "reels":
        ordered = topic_tags[:2] + ["#reels"] + topic_tags[2:6]
    else:
        ordered = topic_tags[:6]

    def contains(hashtag: str) -> bool:
        return hashtag in {t.lower() for t in ordered}

    # Geniş erişim etiketleriyle tamamla
    for item in defaults:
        if len(ordered) >= max_tags:
            break
        hashtag = _clean_hashtag(item)
        if hashtag and not contains(hashtag):
            ordered.append(hashtag)

    # Hâlâ eksikse anahtar kelimelerden türet
    for tag in script.get("tags") or []:
        if len(ordered) >= max_tags:
            break
        words = re.findall(r"[\wçğıöşüÇĞİÖŞÜ]+", str(tag))
        if not words:
            continue
        hashtag = _clean_hashtag("".join(words[:2]))
        if hashtag and not contains(hashtag):
            ordered.append(hashtag)

    return ordered[:max_tags]


def build_description(script: dict[str, Any], kind: str, cfg: dict[str, Any]) -> str:
    """Kısa açıklama + bölümler, kanıt & kaynakça, kurgu notu + hashtag'ler."""
    upload_cfg = cfg.get("upload", {}) or {}
    mode = str(script.get("mode") or "realistic").strip().lower()
    story = script.get("story") if isinstance(script.get("story"), dict) else None

    raw_description = str(script.get("description") or "").strip()
    description = HASHTAG_RE.sub("", raw_description)
    description = re.sub(r"\s+", " ", description).strip()

    parts: list[str] = []

    if mode == "story" and story:
        series_title = str(story.get("series_title") or "").strip()
        ep_no = story.get("episode_number") or 1
        ep_title = str(story.get("episode_title") or "").strip()
        header = f"{series_title} — Bölüm {ep_no}" if series_title else f"Hikâye — Bölüm {ep_no}"
        if ep_title:
            header += f": {ep_title}"
        parts.append(header)

    if description:
        parts.append(description)
    elif mode == "story" and story and str(story.get("summary") or "").strip():
        parts.append(str(story["summary"]).strip())

    # Feed videolarında bölüm zaman damgaları
    if kind == "feed" and upload_cfg.get("chapters", True):
        chapters = script.get("_chapters") or []
        if chapters:
            lines = ["Bölümler:"]
            for start, label in chapters:
                lines.append(f"{start} {label}")
            parts.append("\n".join(lines))

    # Gerçekçi mod: kanıtlar ve kaynakça
    if mode == "realistic" and upload_cfg.get("show_sources", True):
        evidence = [e for e in (script.get("evidence") or []) if isinstance(e, dict)]
        if evidence:
            lines = ["Kanıtlar:"]
            for index, item in enumerate(evidence, 1):
                claim = str(item.get("claim") or "").strip()
                proof = str(item.get("proof") or "").strip()
                source = str(item.get("source") or "").strip()
                if not claim and not proof:
                    continue
                base = claim.rstrip(" .:;…")
                if base and proof:
                    line = f"{index}. {base}: {proof}"
                else:
                    line = f"{index}. {base or proof}"
                if source:
                    line += f" (Kaynak: {source})"
                lines.append(line)
            if len(lines) > 1:
                parts.append("\n".join(lines))

        sources = [s for s in (script.get("sources") or []) if isinstance(s, dict) and s.get("url")]
        if sources:
            lines = ["Kaynakça:"]
            for index, item in enumerate(sources, 1):
                title = str(item.get("title") or "Kaynak").strip()
                publisher = str(item.get("publisher") or "").strip()
                url = str(item.get("url") or "").strip()
                meta = f" ({publisher})" if publisher and publisher.lower() not in title.lower() else ""
                lines.append(f"{index}. {title}{meta}: {url}")
            parts.append("\n".join(lines))

    if mode == "realistic" and script.get("sources_insufficient"):
        parts.append(
            "Kaynak notu: Bu konu için yeterli sayıda doğrulanmış kaynak bulunamadı; "
            "bilgileri başka kaynaklardan da kontrol et."
        )

    # Kurgu / hikâye notu
    if mode == "fiction":
        disclaimer = str(upload_cfg.get("fiction_disclaimer") or DEFAULT_FICTION_DISCLAIMER).strip()
        if disclaimer:
            parts.append(disclaimer)
    elif mode == "story":
        parts.append("Bu bir hikâye serisidir; olaylar ve karakterler kurgudur.")

    hashtags = build_hashtags(script, kind, cfg)
    hashtag_line = " ".join(hashtags)
    body = "\n\n".join(parts).strip()
    limit = 2200  # Instagram açıklama limiti
    if hashtag_line:
        room = limit - len(hashtag_line) - 2
        if len(body) > room:
            body = body[: max(0, room - 1)].rstrip() + "…"
        return "\n\n".join(part for part in (body, hashtag_line) if part)
    return body[:limit]


def build_tags(script: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    """Instagram etiketleri (anahtar kelimeler): küçük harf, tekrarsız."""
    tags: list[str] = []
    seen: set[str] = set()
    for raw in script.get("tags") or []:
        text = " ".join(str(raw).strip().lower().split())
        if not text or text in seen:
            continue
        seen.add(text)
        tags.append(text)
    for hashtag in script.get("hashtags") or []:
        text = _clean_hashtag(hashtag).lstrip("#")
        if text and text != "reels" and text not in seen:
            seen.add(text)
            tags.append(text)

    mode = str(script.get("mode") or "").strip().lower()
    extra = {
        "story": ["hikaye", "sesli hikaye", "türkçe hikaye", "hikaye serisi"],
        "fiction": ["bilim kurgu", "kurgu", "hayal ürünü"],
    }.get(mode, [])
    for tag in extra:
        if tag not in seen:
            seen.add(tag)
            tags.append(tag)

    limited: list[str] = []
    total = 0
    for tag in tags:
        if len(limited) >= 18 or total + len(tag) + 1 > 450:
            break
        limited.append(tag)
        total += len(tag) + 1
    return limited


def build_title(script: dict[str, Any], kind: str, cfg: dict[str, Any]) -> str:
    base_title = (script.get("title") or "Yeni Video").strip() or "Yeni Video"
    budget = 150  # Instagram başlık önerilen uzunluğu

    story = script.get("story") if isinstance(script.get("story"), dict) else None
    if story and story.get("series_title"):
        title = _compose_story_title(story, base_title, budget)
    else:
        title = _clip_title(base_title, budget)
    return title[:150]


def _service_url() -> str:
    return GRAPH_BASE


def _ig_account_id(cfg: dict[str, Any]) -> str:
    from .config import env
    return env("INSTAGRAM_ACCOUNT_ID", required=True)


def _access_token(cfg: dict[str, Any]) -> str:
    from .config import env
    return env("INSTAGRAM_ACCESS_TOKEN", required=True)


def _poll_container(container_id: str, token: str, *, attempts: int = 30, interval: float = 5.0) -> bool:
    """Media container hazır (FINISHED) olana kadar durumunu sorgula.

    Instagram tarafında video işleme birkaç saniyeden birkaç dakikaya sürebilir;
    hazır olmadan publish etmek hata verir. Durum: IN_PROGRESS → FINISHED,
    ya da ERROR / EXPIRED / PUBLISHED.
    """

    import requests

    for attempt in range(1, max(1, attempts) + 1):
        try:
            resp = requests.get(
                f"{_service_url()}/{container_id}",
                params={"fields": "status_code,status", "access_token": token},
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Container durumu sorgulanamadı (%d/%d): %s", attempt, attempts, exc)
            if interval > 0:
                time.sleep(interval)
            continue
        if resp.status_code != 200:
            log.warning(
                "Container durumu alınamadı (%d/%d): HTTP %d — %s",
                attempt,
                attempts,
                resp.status_code,
                resp.text[:300],
            )
            if interval > 0:
                time.sleep(interval)
            continue
        data = resp.json() if resp.content else {}
        status_code = str(data.get("status_code") or data.get("status") or "").upper()
        if status_code in ("FINISHED", "PUBLISHED"):
            log.info("Instagram container hazır: %s (%s)", container_id, status_code)
            return True
        if status_code in ("ERROR", "EXPIRED"):
            log.error("Instagram container başarısız: %s — durum: %s", container_id, data.get("status") or status_code)
            return False
        if attempt < attempts and interval > 0:
            time.sleep(interval)
    log.error("Instagram container zaman aşımına uğradı (hazır olmadı): %s", container_id)
    return False


def _upload_file(container_id: str, token: str, video_path: Path) -> bool:
    """MP4'ü resumable upload ile doğrudan Instagram container'ına gönder."""
    import requests

    size = video_path.stat().st_size
    try:
        with video_path.open("rb") as fh:
            resp = requests.post(
                f"{RUPLOAD_BASE}/{container_id}",
                headers={
                    "Authorization": f"OAuth {token}",
                    "offset": "0",
                    "file_size": str(size),
                },
                data=fh,
                timeout=600,
            )
    except Exception as exc:  # noqa: BLE001
        log.error("Video Instagram'a gönderilemedi: %s", exc)
        return False
    try:
        ok = resp.status_code == 200 and bool(resp.json().get("success"))
    except ValueError:
        ok = False
    if not ok:
        log.error("Instagram videoyu kabul etmedi: HTTP %d — %s", resp.status_code, resp.text[:500])
        return False
    log.info("Video Instagram'a gönderildi: %.1f MB", size / 1e6)
    return True


def _create_container(account_id: str, body: dict[str, Any]) -> tuple[str, bool]:
    """Media container oluştur. Dönüş: (container id ya da "", token geçersiz mi)."""
    import requests

    try:
        resp = requests.post(f"{_service_url()}/{account_id}/media", data=body, timeout=60)
    except Exception as exc:  # noqa: BLE001
        log.error("Instagram media container isteği başarısız: %s", exc)
        return "", False
    try:
        data = resp.json()
    except ValueError:
        data = {}
    creation_id = str(data.get("id") or "") if resp.status_code in (200, 201) else ""
    if creation_id:
        log.info("Instagram media container oluşturuldu: %s", creation_id)
        return creation_id, False
    log.error("Instagram media container oluşturulamadı: HTTP %d — %s", resp.status_code, resp.text[:500])
    return "", (data.get("error") or {}).get("code") == 190


def _container_status(container_id: str, token: str) -> str:
    import requests

    try:
        resp = requests.get(
            f"{_service_url()}/{container_id}",
            params={"fields": "status_code", "access_token": token},
            timeout=30,
        )
        return str(resp.json().get("status_code") or "").upper()
    except Exception:  # noqa: BLE001
        return ""


@contextmanager
def _gecici_adres(video_path: Path) -> Iterator[str]:
    """MP4'e Instagram'ın çekebileceği kısa ömürlü bir adres ver, çıkışta sil.

    GitHub'da taslak (listelenmeyen, etiketsiz) bir release'e eklenir; adres GitHub'ın
    süreli imzalı bağlantısıdır. Actions dışında ya da hata olursa "" verir.
    """
    import requests

    from .config import env

    repo, gh_token = env("GITHUB_REPOSITORY"), env("GITHUB_TOKEN")
    if not repo or not gh_token:
        log.error("Geçici adres açılamadı: GITHUB_TOKEN / GITHUB_REPOSITORY yok.")
        yield ""
        return
    headers = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"}
    release_url = ""
    adres = ""
    try:
        try:
            etiket = f"gecici-yayin-{int(time.time())}"
            resp = requests.post(
                f"{GITHUB_API}/repos/{repo}/releases",
                headers=headers,
                json={"tag_name": etiket, "name": etiket, "draft": True},
                timeout=60,
            )
            resp.raise_for_status()
            release = resp.json()
            release_url = release["url"]
            with video_path.open("rb") as fh:
                resp = requests.post(
                    release["upload_url"].split("{")[0],
                    params={"name": "video.mp4"},
                    headers={**headers, "Content-Type": "video/mp4"},
                    data=fh,
                    timeout=600,
                )
            resp.raise_for_status()
            resp = requests.get(
                resp.json()["url"],
                headers={**headers, "Accept": "application/octet-stream"},
                allow_redirects=False,
                timeout=60,
            )
            adres = resp.headers.get("Location", "")
            if not adres:
                log.error("Geçici adres alınamadı: HTTP %d", resp.status_code)
        except Exception as exc:  # noqa: BLE001
            log.error("Geçici adres açılamadı: %s", exc)
        yield adres
    finally:
        if release_url:
            try:
                requests.delete(release_url, headers=headers, timeout=60).raise_for_status()
            except Exception as exc:  # noqa: BLE001
                log.warning("Geçici taslak release silinemedi, elle sil: %s", exc)


def upload_video(
    video_path: Path,
    script: dict[str, Any],
    kind: str,
    cfg: dict[str, Any],
    publish_at_utc: str,
    thumbnail_path: Path | None = None,
) -> str:
    """Videoyu Instagram'a yükle ve yayınla.

    Container oluşturulur, MP4 doğrudan gönderilir (ya da INSTAGRAM_VIDEO_URL
    tanımlıysa o adresten çekilir), FINISHED olunca yayınlanır.

    Dönüş: Instagram media ID (hata varsa "")
    """
    from .config import env

    video_url = (env("INSTAGRAM_VIDEO_URL") or "").strip()
    account_id = _ig_account_id(cfg)
    token = _access_token(cfg)

    description = build_description(script, kind, cfg)

    import requests

    # 1. Container oluştur ve videoyu ilet
    #    Tekil videolarda (kare feed videosu dahil) geçerli tek tür REELS'tir;
    #    share_to_feed ile gönderi akışta da görünür.
    container_body = {
        "caption": description,
        "access_token": token,
        "media_type": "REELS",
        "share_to_feed": "true",
    }
    try:
        attempts = int((env("INSTAGRAM_POLL_ATTEMPTS") or "60").strip())
    except ValueError:
        attempts = 60
    try:
        interval = float((env("INSTAGRAM_POLL_SECONDS") or "10").strip())
    except ValueError:
        interval = 10.0

    def hazir_mi(container_id: str) -> bool:
        # 2. Container hazır olana kadar bekle (en fazla ~10 dk)
        return _poll_container(container_id, token, attempts=attempts, interval=interval)

    if video_url:
        creation_id, _ = _create_container(account_id, {**container_body, "video_url": video_url})
        if not creation_id or not hazir_mi(creation_id):
            return ""
    else:
        creation_id, token_gecersiz = _create_container(account_id, {**container_body, "upload_type": "resumable"})
        if token_gecersiz:
            return ""
        if creation_id and _upload_file(creation_id, token, video_path):
            if not hazir_mi(creation_id):
                return ""
        else:
            # Meta doğrudan yüklemeyi Facebook Login for Business uygulamalarıyla sınırlıyor.
            # Kabul edilmezse aynı video kısa ömürlü bir adresten çektirilir; henüz hiçbir
            # şey yayınlanmadığı için çift paylaşım olmaz.
            log.warning("Doğrudan yükleme olmadı, geçici adres yöntemi deneniyor.")
            with _gecici_adres(video_path) as adres:
                if not adres:
                    return ""
                creation_id, _ = _create_container(account_id, {**container_body, "video_url": adres})
                if not creation_id or not hazir_mi(creation_id):
                    return ""

    # 3. Container'ı yayınla
    try:
        publish_resp = requests.post(
            f"{_service_url()}/{account_id}/media_publish",
            data={"creation_id": creation_id, "access_token": token},
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001
        log.error("Instagram media publish isteği başarısız: %s", type(exc).__name__)
        # Cevap yolda kaybolmuş olabilir: yayınlandıysa başarısız sayıp ertesi gün tekrar paylaşma.
        if _container_status(creation_id, token) == "PUBLISHED":
            log.warning("Video yine de yayınlanmış; gönderi kimliği alınamadı.")
            return creation_id
        return ""
    if publish_resp.status_code not in (200, 201):
        log.error(
            "Instagram media publish edilemedi: HTTP %d — %s",
            publish_resp.status_code,
            publish_resp.text[:500],
        )
        return ""

    publish_data = publish_resp.json() if publish_resp.content else {}
    media_id = publish_data.get("id")
    log.info("Instagram'da yayınlandı: media_id=%s", media_id)

    # 4. Thumbnail (kapak) yalnızca yerelde saklanır; Reels kapağı Instagram'da
    #    seçilebilir ya da cover_url ile container oluşturulurken verilebilir.
    if thumbnail_path and thumbnail_path.exists():
        log.info("Kapak dosyası yerelde hazır: %s (Instagram cover'u manuel ayarlanabilir)", thumbnail_path.name)

    return str(media_id) if media_id else ""


def verify_credentials() -> None:
    """Kimlik bilgilerinin çalıştığını hızlıca doğrula."""
    import requests

    from .config import env

    account_id = env("INSTAGRAM_ACCOUNT_ID", required=True)
    token = env("INSTAGRAM_ACCESS_TOKEN", required=True)
    resp = requests.get(
        f"{_service_url()}/{account_id}",
        params={"fields": "id,username", "access_token": token},
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Instagram kimlik doğrulama başarısız: HTTP {resp.status_code} — {resp.text[:300]}")
    data = resp.json()
    log.info("Instagram hesap doğrulandı: @%s", data.get("username"))


def instagram_url(media_id: str | None, kind: str = "reels") -> str | None:
    """Media ID'den Instagram gönderi adresi üret (Reels → /reel/, Feed → /p/)."""
    if not media_id:
        return None
    slug = "reel" if str(kind).lower() == "reels" else "p"
    return f"https://www.instagram.com/{slug}/{media_id}/"