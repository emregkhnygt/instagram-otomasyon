"""Görsel kaynakları: AI görsel, stok video ve yazı kartları.

Her fonksiyon başarısız olursa bir üst katman yedek türe düşer, böylece
video üretimi hiçbir zaman tek bir servise bağlı kalmaz.
"""

from __future__ import annotations

import hashlib
import logging
import math
import random
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import env
from .fonts import find_font

log = logging.getLogger(__name__)

POLLINATIONS = "https://image.pollinations.ai/prompt/{prompt}"
PEXELS_VIDEO = "https://api.pexels.com/videos/search"

# Pollinations ücretsiz katmanı: ağ (IP) başına 45 saniyede 1 görsel.
# İstekler bu aralıkla sıraya sokulur; aksi halde 2. görselden itibaren 402 FREE_LIMIT gelir.
POLLINATIONS_MIN_INTERVAL = 50.0
POLLINATIONS_MAX_ATTEMPTS = 5
_poll_lock = threading.Lock()
_poll_last_start = 0.0
_poll_last_done = 0.0
_poll_next_allowed = 0.0

# Yazı kartları için sıcak ve sinematik paletler (üst, alt renk)
PALETTES = [
    ((13, 27, 62), (94, 23, 235)),
    ((15, 32, 39), (32, 58, 67)),
    ((40, 11, 44), (197, 52, 82)),
    ((10, 10, 20), (255, 138, 0)),
    ((6, 22, 34), (0, 150, 136)),
    ((28, 10, 40), (255, 61, 129)),
    ((8, 8, 12), (255, 214, 10)),
    ((20, 20, 30), (120, 190, 255)),
]


def _slug(text: str, limit: int = 40) -> str:
    keep = "".join(ch if ch.isalnum() else "-" for ch in text.lower())
    while "--" in keep:
        keep = keep.replace("--", "-")
    return keep.strip("-")[:limit] or "sahne"


# --------------------------------------------------------------------------
# AI görsel (Pollinations — anahtar gerektirmez, ücretsiz katman)
# --------------------------------------------------------------------------

def _reset_poll_pacing() -> None:
    """Testler için bekleme durumunu sıfırla."""
    global _poll_last_start, _poll_last_done, _poll_next_allowed
    _poll_last_start = 0.0
    _poll_last_done = 0.0
    _poll_next_allowed = 0.0


def _poll_wait_turn(min_interval: float) -> None:
    """Bir sonraki Pollinations isteği için kota penceresini bekle (iş parçacığı güvenli)."""
    global _poll_last_start
    with _poll_lock:
        now = time.monotonic()
        ready_at = max(
            _poll_last_done + min_interval,
            _poll_last_start + min_interval,
            _poll_next_allowed,
        )
        wait = ready_at - now
        if wait > 0.05:
            log.info("AI görsel kotası: %.0f sn bekleniyor (ücretsiz katman: 45 sn'de 1 görsel)", wait)
            time.sleep(wait)
        _poll_last_start = time.monotonic()


def _poll_mark_done() -> None:
    """İsteğin bittiği anı kaydet; sonraki istek bu andan itibaren aralık kadar bekler."""
    global _poll_last_done
    with _poll_lock:
        _poll_last_done = time.monotonic()


def _poll_cooldown(seconds: float) -> None:
    """Sunucunun istediği ek bekleme süresini (Retry-After) kaydet."""
    global _poll_next_allowed
    if seconds <= 0:
        return
    with _poll_lock:
        _poll_next_allowed = max(_poll_next_allowed, time.monotonic() + seconds)


def _retry_after_seconds(resp: Any) -> float:
    raw = str(resp.headers.get("Retry-After") or "").strip()
    if not raw:
        return 0.0
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 0.0


def _poll_error_detail(resp: Any) -> str:
    try:
        payload = resp.json()
        err = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err, dict):
            return f"{err.get('code') or ''} {err.get('message') or ''}".strip()
    except Exception:  # noqa: BLE001
        pass
    return resp.text[:200].replace("\n", " ")


def ai_image(
    prompt: str,
    width: int,
    height: int,
    out_path: Path,
    model: str = "flux",
    min_interval: float = POLLINATIONS_MIN_INTERVAL,
    max_attempts: int = POLLINATIONS_MAX_ATTEMPTS,
) -> Path:
    """Pollinations ile ücretsiz AI görsel üret.

    Ücretsiz katman ağ başına 45 saniyede 1 görsel verir. İstekler `min_interval`
    aralıkla sıraya sokulur; 402/429/5xx yanıtlarında Retry-After kadar beklenip
    yeniden denenir. `POLLINATIONS_API_KEY` tanımlıysa (opsiyonel, ücretsiz kayıt)
    kota beklemesi kaldırılır ve istek Bearer başlığıyla gönderilir. Tüm denemeler
    biterse hata fırlatır (çağıran stok videoya ya da yazı kartına düşer).
    """
    style = (
        ", cinematic lighting, shallow depth of field, high detail, "
        "professional color grading, no text, no watermark"
    )
    full_prompt = (prompt + style).strip()
    seed = int(hashlib.sha256(full_prompt.encode()).hexdigest()[:8], 16) % 1_000_000

    params = {
        "width": width,
        "height": height,
        "seed": seed,
        "model": model,
        "nologo": "true",
        "enhance": "true",
    }
    url = POLLINATIONS.format(prompt=requests.utils.quote(full_prompt, safe=""))
    attempts = max(1, int(max_attempts))
    interval = max(0.0, float(min_interval))
    # Opsiyonel: ücretsiz Pollinations API anahtarı varsa 45 sn'lik anonim kota uygulanmaz.
    api_key = (env("POLLINATIONS_API_KEY") or "").strip()
    headers: dict[str, str] | None = {"Authorization": f"Bearer {api_key}"} if api_key else None
    if api_key:
        interval = 0.0
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        _poll_wait_turn(interval)
        try:
            resp = requests.get(url, params=params, timeout=180, headers=headers)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            _poll_cooldown(5.0)
            log.warning("AI görsel isteği başarısız (deneme %d/%d): %s", attempt, attempts, exc)
            continue
        finally:
            _poll_mark_done()

        status = resp.status_code
        if status == 200:
            content_type = str(resp.headers.get("content-type") or "").lower()
            problem: Exception | None = None
            if "image" not in content_type and not resp.content[:3] == b"\xff\xd8\xff":
                problem = RuntimeError(f"Görsel yerine '{content_type or 'bilinmeyen'}' döndü: {resp.text[:160]}")
            elif len(resp.content) < 5000:
                problem = RuntimeError(f"Görsel çok küçük ({len(resp.content)} bayt)")
            else:
                out_path.write_bytes(resp.content)
                try:
                    with Image.open(out_path) as probe:
                        probe.verify()
                    return out_path
                except Exception as exc:  # noqa: BLE001
                    problem = RuntimeError(f"Geçersiz görsel dosyası: {exc}")
            last_error = problem
            _poll_cooldown(5.0)
            log.warning("AI görsel yanıtı kullanılamadı (deneme %d/%d): %s", attempt, attempts, last_error)
            continue

        detail = _poll_error_detail(resp)
        retry_after = _retry_after_seconds(resp)
        if retry_after > 0:
            _poll_cooldown(retry_after + 2.0)
        elif status in (402, 408, 429, 500, 502, 503, 504):
            _poll_cooldown(5.0)
        last_error = RuntimeError(f"HTTP {status}: {detail}")

        # Kalıcı istemci hataları (anahtar/istek hatası) için tekrar denemenin anlamı yok.
        if 400 <= status < 500 and status not in (402, 408, 429):
            log.warning("AI görsel isteği reddedildi (HTTP %d): %s", status, detail[:200])
            break
        log.warning(
            "AI görsel denemesi %d/%d başarısız: %s%s",
            attempt,
            attempts,
            last_error,
            " — kota penceresi beklenecek" if attempt < attempts else "",
        )

    raise RuntimeError(f"AI görsel üretilemedi: {last_error}")


# --------------------------------------------------------------------------
# Stok video (Pexels — ücretsiz API anahtarı)
# --------------------------------------------------------------------------

def stock_clip(query: str, width: int, height: int, out_path: Path) -> Path | None:
    """Pexels'ten uygun bir stok video indir. Bulunamazsa None."""
    api_key = env("PEXELS_API_KEY")
    if not api_key or not query:
        return None

    orientation = "portrait" if height > width else "landscape"
    try:
        resp = requests.get(
            PEXELS_VIDEO,
            params={
                "query": query,
                "orientation": orientation,
                "per_page": 20,
                "size": "medium",
            },
            headers={"Authorization": api_key},
            timeout=60,
        )
        resp.raise_for_status()
        videos = resp.json().get("videos", [])
    except Exception as exc:  # noqa: BLE001
        log.warning("Pexels araması başarısız (%s): %s", query, exc)
        return None

    if not videos:
        log.info("Pexels sonuç yok: %s", query)
        return None

    # Yeterince uzun ve yüksek çözünürlüklü ilk 5 adayı karıştır
    candidates = []
    for video in videos:
        if video.get("duration", 0) < 4:
            continue
        files = [f for f in video.get("video_files", []) if (f.get("height") or 0) >= 720]
        if not files:
            continue
        files.sort(key=lambda f: abs((f.get("height") or 0) - height))
        candidates.append(files[0])

    if not candidates:
        return None

    random.shuffle(candidates)
    for file_info in candidates[:3]:
        link = file_info.get("link")
        if not link:
            continue
        try:
            log.info("Stok video indiriliyor: %s", query)
            with requests.get(link, stream=True, timeout=180) as resp:
                resp.raise_for_status()
                with out_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=1 << 16):
                        fh.write(chunk)
            if out_path.stat().st_size > 100_000:
                return out_path
        except Exception as exc:  # noqa: BLE001
            log.warning("Stok video indirilemedi: %s", exc)

    return None


# --------------------------------------------------------------------------
# Yazı kartı (PIL ile üretilir, internet gerektirmez)
# --------------------------------------------------------------------------

def _gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    width, height = size
    base = Image.new("RGB", (1, height))
    for y in range(height):
        t = y / max(1, height - 1)
        base.putpixel(
            (0, y),
            (
                int(top[0] + (bottom[0] - top[0]) * t),
                int(top[1] + (bottom[1] - top[1]) * t),
                int(top[2] + (bottom[2] - top[2]) * t),
            ),
        )
    return base.resize((width, height), Image.BILINEAR)


def _wrap_by_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        if draw.textlength(trial, font=font) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _fit_font(draw: ImageDraw.ImageDraw, text: str, max_width: int, max_height: int, start_size: int) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """Metni kutuya sığdıracak en büyük yazı boyutunu bul."""
    font_path = str(find_font(bold=True))
    size = start_size
    while size > 24:
        font = ImageFont.truetype(font_path, size)
        lines = _wrap_by_width(draw, text, font, max_width)
        line_height = int(size * 1.25)
        if len(lines) * line_height <= max_height:
            return font, lines
        size -= 4
    font = ImageFont.truetype(font_path, 24)
    return font, _wrap_by_width(draw, text, font, max_width)


def text_card(text: str, width: int, height: int, out_path: Path, seed: int = 0) -> Path:
    """Büyük, okunaklı bir yazı kartı üret."""
    rng = random.Random(seed or len(text))
    top, bottom = PALETTES[rng.randrange(len(PALETTES))]

    img = _gradient((width, height), top, bottom)

    # Hafif geometrik doku
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for _ in range(14):
        cx = rng.randint(-width // 4, width + width // 4)
        cy = rng.randint(-height // 4, height + height // 4)
        r = rng.randint(min(width, height) // 12, min(width, height) // 3)
        alpha = rng.randint(6, 20)
        odraw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, alpha))
    overlay = overlay.filter(ImageFilter.GaussianBlur(radius=min(width, height) // 25))
    img = Image.alpha_composite(img.convert("RGBA"), overlay)

    # Vinyet
    vignette = Image.new("L", (width, height), 0)
    vdraw = ImageDraw.Draw(vignette)
    vdraw.ellipse(
        [-width // 3, -height // 3, width + width // 3, height + height // 3],
        fill=255,
    )
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=min(width, height) // 8))
    dark = Image.new("RGBA", (width, height), (0, 0, 0, 150))
    img = Image.composite(img, Image.alpha_composite(img, dark), vignette)

    draw = ImageDraw.Draw(img)
    margin_x = int(width * 0.09)
    margin_y = int(height * 0.16)
    box_w = width - margin_x * 2
    box_h = height - margin_y * 2

    font, lines = _fit_font(draw, text, box_w, int(box_h * 0.8), int(min(width, height) * 0.16))
    line_height = int(font.size * 1.25)
    total_h = line_height * len(lines)
    start_y = (height - total_h) // 2

    # Gölge + metin
    for index, line in enumerate(lines):
        line_w = draw.textlength(line, font=font)
        x = (width - line_w) / 2
        y = start_y + index * line_height
        draw.text((x + 5, y + 7), line, font=font, fill=(0, 0, 0, 160))
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 255))

    # Alt vurgu çizgisi
    accent_y = start_y + total_h + int(line_height * 0.45)
    line_w = int(width * 0.18)
    draw.rectangle(
        [(width - line_w) // 2, accent_y, (width + line_w) // 2, accent_y + max(4, height // 260)],
        fill=(255, 255, 255, 230),
    )

    img.convert("RGB").save(out_path, quality=95)
    return out_path


# --------------------------------------------------------------------------
# Üst düzey: bir sahne için görsel bul
# --------------------------------------------------------------------------

def fetch_scene_visual(
    scene: dict[str, Any],
    index: int,
    width: int,
    height: int,
    workdir: Path,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """Sahne için görsel üret; tür ne olursa olsun bir dosya döndür.

    Dönüş: {"kind": "image"|"video", "path": Path, "source": "ai"|"stock"|"text"}
    """
    visuals_cfg = cfg.get("visuals", {})
    allowed = visuals_cfg.get("allow", ["image", "stock", "text"])
    requested = scene.get("visual_type", "image")
    if requested not in allowed:
        requested = "image"

    order: list[str] = [requested]
    for fallback in ["image", "stock", "text"]:
        if fallback not in order and fallback in allowed:
            order.append(fallback)

    try:
        min_interval = float(visuals_cfg.get("ai_min_interval_seconds", POLLINATIONS_MIN_INTERVAL))
    except (TypeError, ValueError):
        min_interval = POLLINATIONS_MIN_INTERVAL
    try:
        max_attempts = int(visuals_cfg.get("ai_max_attempts", POLLINATIONS_MAX_ATTEMPTS))
    except (TypeError, ValueError):
        max_attempts = POLLINATIONS_MAX_ATTEMPTS

    stem = f"scene-{index:02d}-{_slug(scene.get('text_overlay') or scene['narration'][:30])}"

    for kind in order:
        try:
            if kind == "image":
                path = workdir / f"{stem}.jpg"
                log.info("[%d] AI görsel üretiliyor...", index + 1)
                ai_image(
                    scene["visual_prompt"],
                    width,
                    height,
                    path,
                    model=visuals_cfg.get("ai_model", "flux"),
                    min_interval=min_interval,
                    max_attempts=max_attempts,
                )
                return {"kind": "image", "path": path, "source": "ai"}

            if kind == "stock":
                query = scene.get("stock_query") or _keywords(scene["visual_prompt"])
                path = workdir / f"{stem}.mp4"
                result = stock_clip(query, width, height, path)
                if result:
                    return {"kind": "video", "path": result, "source": "stock"}
                continue

            if kind == "text":
                path = workdir / f"{stem}-text.jpg"
                label = scene.get("text_overlay") or scene["narration"]
                text_card(label, width, height, path, seed=index + 7)
                return {"kind": "image", "path": path, "source": "text"}

        except Exception as exc:  # noqa: BLE001
            log.warning("[%d] '%s' görsel türü başarısız: %s", index + 1, kind, exc)

    # Son çare: yazı kartı her zaman çalışır
    path = workdir / f"{stem}-fallback.jpg"
    text_card(scene.get("text_overlay") or scene["narration"], width, height, path, seed=index)
    return {"kind": "image", "path": path, "source": "text"}


def _keywords(prompt: str, count: int = 4) -> str:
    """İngilizce görsel isteminden stok arama anahtar kelimeleri çıkar."""
    stop = {
        "a", "an", "the", "of", "in", "on", "at", "with", "and", "or", "for",
        "to", "from", "by", "as", "is", "are", "very", "highly", "detailed",
        "cinematic", "lighting", "shot", "view", "close", "up", "wide", "image",
    }
    words = [w.strip(",.!?;:()[]\"'").lower() for w in prompt.split()]
    words = [w for w in words if w and w not in stop and len(w) > 2]
    # En anlamlı görünenleri baştan al
    picked = words[:count] if len(words) >= count else words
    return " ".join(picked) or "abstract background"