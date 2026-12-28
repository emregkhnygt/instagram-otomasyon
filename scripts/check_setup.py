"""Kurulumu doğrula: araçlar, ortam değişkenleri, dosyalar ve yapılandırma.

Kullanım:
    python scripts/check_setup.py
    python scripts/check_setup.py --verify   # Instagram token'ını Graph API'de canlı doğrular
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import video_cfg  # noqa: E402


def check_tool(name: str) -> bool:
    path = shutil.which(name)
    ok = path is not None
    print(f"  [{'OK' if ok else 'YOK'}] {name}" + (f" -> {path}" if ok else ""))
    return ok


def check_env(name: str, required: bool = True) -> bool:
    value = os.environ.get(name, "")
    ok = bool(value)
    mark = "OK" if ok else ("EKSIK" if required else "opsiyonel, yok")
    print(f"  [{'OK' if ok else '!!'}] {name}: {mark}")
    return ok or not required


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Instagram otomasyonu kurulum kontrolü")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="INSTAGRAM_ACCESS_TOKEN ve INSTAGRAM_ACCOUNT_ID ile Graph API'ye canlı istek at",
    )
    args = parser.parse_args(argv)

    print("\n1) Araçlar")
    tools_ok = all([check_tool("ffmpeg"), check_tool("ffprobe"), check_tool("python")])

    print("\n2) Ortam değişkenleri (LLM)")
    gemini = check_env("GEMINI_API_KEY", required=False)
    openrouter = check_env("OPENROUTER_API_KEY", required=False)
    llm_ok = gemini or openrouter
    if not llm_ok:
        print("     -> UYARI: En az bir LLM anahtarı gerekli (GEMINI_API_KEY önerilir)")
    check_env("PEXELS_API_KEY", required=False)
    if not check_env("POLLINATIONS_API_KEY", required=False):
        print("     -> AI görseller anonim 45 sn kotasıyla sıraya girer; ücretsiz anahtar eklersen hızlanır")

    print("\n3) Ortam değişkenleri (Instagram Graph API)")
    token_ok = check_env("INSTAGRAM_ACCESS_TOKEN")
    ig_account_ok = check_env("INSTAGRAM_ACCOUNT_ID")
    ig_ok = token_ok and ig_account_ok
    if check_env("INSTAGRAM_VIDEO_URL", required=False) and os.environ.get("INSTAGRAM_VIDEO_URL"):
        print("     -> UYARI: INSTAGRAM_VIDEO_URL tanımlı: üretilen dosya yerine her seferinde bu adresteki video yayınlanır")
    print("     Not: Instagram token'ları ~60 günde dolar; süresi dolunca yenile (scripts/setup_instagram_auth.py).")

    print("\n4) Ortam değişkenleri (Google Drive yedeği, opsiyonel)")
    check_env("GDRIVE_FOLDER_ID", required=False)
    drive_ok = all(
        [
            check_env("YOUTUBE_CLIENT_ID", required=False),
            check_env("YOUTUBE_CLIENT_SECRET", required=False),
            check_env("YOUTUBE_REFRESH_TOKEN", required=False),
        ]
    )
    if not drive_ok:
        print("     -> Drive yedeği kapalı kalır (durum dosyaları yine GitHub deposunda tutulur)")

    print("\n5) Dosyalar")
    for rel in [
        "config.yaml",
        "topics.yaml",
        "state/history.json",
        "state/trends.json",
        "state/stories.json",
        "docs/index.html",
        ".github/workflows/reels.yml",
        ".github/workflows/feed.yml",
        ".github/workflows/trends.yml",
    ]:
        p = ROOT / rel
        print(f"  [{'OK' if p.exists() else 'yok'}] {rel}")

    print("\n6) Yapılandırma")
    try:
        import json

        import yaml

        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
        account = cfg.get("account") or {}
        content = cfg.get("content") or {}
        story_cfg = cfg.get("story") or {}
        storage = cfg.get("storage") or {}
        trends = cfg.get("trends") or {}
        upload_cfg = cfg.get("upload") or {}
        reels = video_cfg(cfg, "reels")
        feed = video_cfg(cfg, "feed")
        print(f"  Hesap: {account.get('name', '?')}")
        print(f"  Ses:   {account.get('voice', 'tr-TR-EmelNeural')} ({account.get('pitch', '+0Hz')})")
        print(
            f"  İçerik türü: {content.get('type', 'auto')} "
            f"(gerçekçi modda min {content.get('min_sources', 2)} – maks {content.get('max_sources', 5)} kaynak, "
            f"zorunlu={'evet' if content.get('require_min_sources') else 'hayır'})"
        )
        print(
            f"  Trend motoru: önce trendler={trends.get('prefer_over_queue', True)}, "
            f"bilim kurgu şansı={trends.get('scifi_chance', 0.25)}"
        )
        print(
            f"  Reels: {reels.get('width')}x{reels.get('height')} @ {reels.get('fps')} fps · "
            f"hedef {reels.get('target_seconds')} sn · {reels.get('min_scenes')}-{reels.get('max_scenes')} sahne"
        )
        print(
            f"  Feed:  {feed.get('width')}x{feed.get('height')} @ {feed.get('fps')} fps · "
            f"hedef {feed.get('target_seconds')} sn · {feed.get('min_scenes')}-{feed.get('max_scenes')} sahne"
        )
        print(f"  Zaman dilimi: {cfg.get('schedule', {}).get('timezone', 'Europe/Istanbul')}")
        print(f"  Aktif hikâye serisi: {story_cfg.get('active_series') or '(en son seri otomatik)'}")
        print(
            f"  Açıklama: en fazla {upload_cfg.get('max_hashtags', 10)} hashtag · "
            f"bölümler={'açık' if upload_cfg.get('chapters', True) else 'kapalı'} · "
            f"kaynakça={'açık' if upload_cfg.get('show_sources', True) else 'kapalı'}"
        )
        print(
            f"  Bulut: Drive yedeği={'açık' if storage.get('drive_backup', True) else 'kapalı'} · "
            "durum dosyaları repoda (state/)"
        )

        stories_path = ROOT / "state" / "stories.json"
        if stories_path.exists():
            try:
                stories = json.loads(stories_path.read_text(encoding="utf-8")).get("stories", [])
                print(f"  Kayıtlı hikâye serisi: {len(stories)}")
            except Exception:  # noqa: BLE001
                print("  [UYARI] state/stories.json okunamadı (yeni dosya gibi davranılacak)")
        trends_path = ROOT / "state" / "trends.json"
        if trends_path.exists():
            try:
                tdata = json.loads(trends_path.read_text(encoding="utf-8"))
                print(f"  Trend önbelleği: {len(tdata.get('signals', []))} sinyal · {tdata.get('fetched_at', '?')}")
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"  [HATA] config.yaml okunamadı: {exc}")
        return 1

    verified: bool | None = None
    if args.verify:
        print("\n7) Canlı Instagram doğrulaması")
        if not ig_ok:
            print("  [ATLANDI] INSTAGRAM_ACCESS_TOKEN ve INSTAGRAM_ACCOUNT_ID gerekli")
            verified = False
        else:
            try:
                from src import upload

                upload.verify_credentials()
                print("  [OK] Token ve hesap Graph API tarafından doğrulandı")
                verified = True
            except Exception as exc:  # noqa: BLE001
                print(f"  [HATA] {exc}")
                verified = False

    print("\nSonuç:")
    ready = tools_ok and ig_ok and llm_ok and (verified is not False)
    if ready:
        print("  Her şey hazır görünüyor.")
        if not drive_ok:
            print("  (Drive yedeği için YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN eklenebilir.)")
        return 0
    print("  Eksikler var — README'deki kurulum adımlarına bak.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
