"""Video kapağı (thumbnail) üretimi — 1080x1920 (Reels) veya 1080x1080 (Feed), PIL ile, ücretsiz."""

from __future__ import annotations

import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .fonts import find_font

log = logging.getLogger(__name__)


def _cover(image: Image.Image, width: int, height: int) -> Image.Image:
    """Görseli kırpmadan kutuya kapla."""
    src_w, src_h = image.size
    scale = max(width / src_w, height / src_h)
    new_size = (int(src_w * scale + 0.5), int(src_h * scale + 0.5))
    resized = image.resize(new_size, Image.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def make_thumbnail(
    title: str,
    background: Path | None,
    out_path: Path,
    width: int = 1080,
    height: int = 1920,
    blur: float = 0.0,
) -> Path:
    """Başlık metnini arka plan görselinin üzerine bindirip kapak üret.

    blur > 0 ise arka plan bulanıklaştırılır (ör. arka plan yazı kartıysa
    üzerindeki büyük metin okunmaz hale gelsin diye).
    """
    if background and background.exists():
        try:
            img = _cover(Image.open(background).convert("RGB"), width, height)
            if blur and blur > 0:
                img = img.filter(ImageFilter.GaussianBlur(radius=float(blur)))
        except Exception as exc:  # noqa: BLE001
            log.warning("Kapak arka planı açılamadı: %s", exc)
            img = Image.new("RGB", (width, height), (16, 18, 28))
    else:
        img = Image.new("RGB", (width, height), (16, 18, 28))

    # Sol taraftan karartma — yazı okunaklı olsun
    shade = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shade)
    for x in range(width):
        t = 1.0 - x / (width * 0.92)
        alpha = int(200 * (t ** 1.2)) if t > 0 else 0
        sdraw.line([(x, 0), (x, height)], fill=(0, 0, 0, max(0, min(210, alpha))))
    img = Image.alpha_composite(img.convert("RGBA"), shade)

    draw = ImageDraw.Draw(img)
    font_path = str(find_font(bold=True))
    margin_x = 70
    max_width = int(width * 0.62)

    size = 92
    while size > 40:
        font = ImageFont.truetype(font_path, size)
        lines = _wrap(draw, title, font, max_width)
        if len(lines) <= 3:
            break
        size -= 6

    line_height = int(font.size * 1.18)
    total_height = line_height * len(lines)
    start_y = (height - total_height) // 2

    for index, line in enumerate(lines):
        y = start_y + index * line_height
        draw.text((margin_x + 5, y + 6), line, font=font, fill=(0, 0, 0, 200))
        draw.text((margin_x, y), line, font=font, fill=(255, 255, 255, 255))

    # Alt şerit vurgu
    accent = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    adraw = ImageDraw.Draw(accent)
    adraw.rectangle([margin_x, start_y + total_height + 26, margin_x + 150, start_y + total_height + 36],
                    fill=(255, 212, 59, 255))
    img = Image.alpha_composite(img, accent)

    img.convert("RGB").save(out_path, "JPEG", quality=90)
    log.info("Kapak üretildi: %s", out_path.name)
    return out_path