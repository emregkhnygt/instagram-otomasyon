"""Uçtan uca duman testi — LLM ve Instagram olmadan montaj hattını doğrular.

Kullanım:
    python scripts/smoke_test.py

Doğrular:
  * İnsanileştirilmiş edge-tts seslendirmesi (WAV) + kelime zamanlamaları
  * Ses işleme zinciri (audiofx)
  * Altyazı üretimi (en az 1 altyazı öbeği)
  * Sahne klipleri, birleştirme, müzik miksi, altyazı yakma
  * Kapak: stok video karesi (bulanık değil) ve yazı kartı (bulanık) yolları
  * Açıklama + hashtag + etiket + başlık üretimi (upload yardımcıları, Instagram kuralları)
"""

from __future__ import annotations

import json
import shutil
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import assemble, audiofx, main as main_mod, music, subtitles, thumbnail, tts, upload  # noqa: E402
from src.config import load_config, video_cfg  # noqa: E402


def main() -> int:
    cfg = load_config()
    kind = "reels"
    vcfg = video_cfg(cfg, kind)
    width, height, fps = int(vcfg["width"]), int(vcfg["height"]), int(vcfg["fps"])
    workdir = ROOT / "output" / "smoke"
    workdir.mkdir(parents=True, exist_ok=True)
    scenes_dir = workdir / "scenes"
    shutil.rmtree(scenes_dir, ignore_errors=True)
    scenes_dir.mkdir(parents=True)

    scenes = [
        {
            "narration": "Uzayda ses neden duyulmaz biliyor musun? Aslında cevap sandığından çok daha basit.",
            "text_overlay": "UZAYDA SES",
        },
        {
            "narration": "Çünkü ses, havada titreşen moleküllerin birbirine aktardığı bir dalgadır.",
            "text_overlay": "ORTAM GEREK",
        },
        {
            "narration": "Boşlukta ise titreşecek hiçbir molekül yoktur. Yani sesin yayılacağı bir ortam bulunmaz.",
            "text_overlay": "SESSİZLİK",
        },
        {
            "narration": "Bu yüzden uzayda yaşanan patlamalar bile aslında tamamen sessizdir.",
            "text_overlay": "TAMAMEN SESSİZ",
        },
    ]

    account = cfg.get("account", {})
    voice = account.get("voice", "tr-TR-EmelNeural")
    pitch = account.get("pitch", "+0Hz")
    rate = account.get("voice_rate_reels", "+8%")

    words_per_scene = []
    audio_files = []
    clips = []
    durations = []
    text_cards = []
    scene_visuals = []

    for i, sc in enumerate(scenes):
        raw_audio = scenes_dir / f"scene-{i:02d}.wav"
        print(f"[{i + 1}/{len(scenes)}] TTS ({voice}, {rate}, {pitch})...")
        words = tts.synthesize(
            sc["narration"], voice, rate, raw_audio, language="tr", pitch=pitch, cfg=cfg
        )
        if not words:
            raise AssertionError(f"Sahne {i}: kelime zamanlaması boş döndü")
        fx_audio = scenes_dir / f"scene-{i:02d}-fx.wav"
        if (cfg.get("voice_fx") or {}).get("enabled", True):
            audio = audiofx.apply_voice_fx(raw_audio, fx_audio, cfg)
        else:
            audio = raw_audio
        dur = tts.probe_duration(audio)
        tail = main_mod.TAIL_REELS
        print(f"    -> {len(words)} kelime, {dur:.2f}s ses")
        words_per_scene.append(words)
        audio_files.append(audio)
        durations.append(dur + tail)

        card = scenes_dir / f"card-{i:02d}.jpg"
        visuals_text = sc["text_overlay"]
        _text_card(visuals_text, width, height, card, seed=i)
        text_cards.append(card)
        clip = scenes_dir / f"clip-{i:02d}.mp4"
        assemble.build_scene_clip({"kind": "image", "path": card}, dur + tail, clip, width, height, fps, i)
        clips.append(clip)
        scene_visuals.append({"kind": "image", "path": card, "source": "text"})

    starts = []
    cursor = 0.0
    for d in durations:
        starts.append(cursor)
        cursor += d
    total = cursor
    print(f"Toplam süre: {total:.2f}s")

    video = assemble.concat_clips(clips, workdir / "silent.mp4", width, height, fps)
    voice_audio = assemble.concat_audio(audio_files, [main_mod.TAIL_REELS] * len(audio_files), workdir / "voice.wav")
    scene_notes = ["Kanıt: Wikipedia - Ses", "Kaynak: Wikipedia - Ses", "", ""]
    scene_ends = [starts[i] + durations[i] - 0.15 for i in range(len(durations))]
    ass = subtitles.build_ass(
        words_per_scene, starts, cfg, kind, width, height, workdir / "subs.ass",
        scene_notes=scene_notes, scene_ends=scene_ends,
    )
    bed = music.build_music(total, workdir / "music.wav")
    mixed = assemble.mix_audio(
        voice_audio, bed, workdir / "mix.wav", float((cfg.get("music") or {}).get("volume", 0.07)), total
    )
    final = assemble.finalize(video, mixed, ass, workdir / "final.mp4", total, kind)

    checks: dict[str, bool] = {}

    # 1) Altyazı öbekleri + kaynak etiketi
    ass_text = ass.read_text(encoding="utf-8")
    dialogue_count = sum(1 for line in ass_text.splitlines() if line.startswith("Dialogue:"))
    checks["altyazi_var"] = dialogue_count > 0
    note_count = sum(1 for line in ass_text.splitlines() if ",Note,," in line)
    checks["kaynak_etiketi"] = "Style: Note," in ass_text and note_count >= 2

    # 2) Final video süresi / boyutu
    final_duration = assemble.probe(final)
    checks["video_suresi"] = abs(final_duration - total) < 1.0 and final_duration > 8.0
    checks["video_boyutu"] = final.stat().st_size > 400_000

    # 3) Kapak: yalnızca yazı kartı varsa bulanıklaştırılır
    only_text_bg, only_text_blur = main_mod._thumbnail_background(
        [{"kind": "image", "path": text_cards[0], "source": "text"}], workdir, cfg
    )
    checks["kapak_yazi_bulanik"] = only_text_bg == text_cards[0] and only_text_blur > 0
    thumb_blur = thumbnail.make_thumbnail(
        "Uzayda ses neden duyulmaz?", only_text_bg, workdir / "thumb-blur.jpg",
        blur=only_text_blur, width=width, height=height,
    )

    # 4) Kapak: stok video varsa karesi alınır, bulanıklaştırılmaz
    stock_bg, stock_blur = main_mod._thumbnail_background(
        [
            {"kind": "image", "path": text_cards[0], "source": "text"},
            {"kind": "video", "path": clips[1], "source": "stock"},
        ],
        workdir,
        cfg,
    )
    checks["kapak_stok_karesi"] = (
        stock_bg is not None and stock_bg.name == "thumb-bg.jpg" and stock_bg.exists() and stock_blur == 0.0
    )
    thumb = thumbnail.make_thumbnail(
        "Uzayda ses neden duyulmaz?", stock_bg, workdir / "thumb.jpg",
        blur=stock_blur, width=width, height=height,
    )

    # 5) Açıklama + hashtag + etiket + başlık (Instagram)
    script = {
        "title": "Uzayda ses neden duyulmaz?",
        "description": "Uzayda sesin neden duyulmadığını basitçe anlatıyoruz. #uzay #bilim",
        "hashtags": ["#uzay", "#bilim", "#fizik", "#keşfet", "#ilginçbilgiler", "#ses"],
        "tags": ["uzay", "ses", "bilim", "fizik"],
        "_chapters": [("0:00", "Giriş"), ("0:12", "Sessizlik")],
    }
    desc_reels = upload.build_description(script, "reels", cfg)
    desc_feed = upload.build_description(script, "feed", cfg)
    reels_tags = desc_reels.splitlines()[-1].split()
    checks["aciklama_reels_ilk3"] = "#reels" in reels_tags[:3] and "#uzay" in reels_tags[:3]
    checks["aciklama_feed_bolum"] = "Bölümler:" in desc_feed and "0:12 Sessizlik" in desc_feed
    checks["aciklama_reels_bolumsuz"] = "Bölümler:" not in desc_reels
    checks["aciklama_limit_2200"] = len(desc_feed) <= 2200 and len(desc_reels) <= 2200
    long_desc = upload.build_description({**script, "description": "x" * 3000}, "reels", cfg)
    checks["aciklama_uzun_kisaltilir"] = len(long_desc) <= 2200 and long_desc.splitlines()[-1].startswith("#")
    max_hashtags = int((cfg.get("upload") or {}).get("max_hashtags", 10))
    checks["hashtag_siniri"] = len(desc_reels.splitlines()[-1].split()) <= max_hashtags
    checks["shorts_yok"] = "#shorts" not in desc_reels.lower()
    checks["baslik_uzunluk"] = len(upload.build_title(script, "reels", cfg)) <= 150
    checks["etiketler"] = len(upload.build_tags(script, cfg)) >= 4
    checks["instagram_url"] = (
        upload.instagram_url("123", "reels") == "https://www.instagram.com/reel/123/"
        and upload.instagram_url("123", "feed") == "https://www.instagram.com/p/123/"
    )

    # 5b) Gerçekçi / hayal ürünü / hikâye modu açıklama + başlık kuralları
    realistic_script = dict(
        script,
        mode="realistic",
        sources=[{"title": "Ses", "url": "https://tr.wikipedia.org/wiki/Ses", "publisher": "Wikipedia"}],
        evidence=[{"claim": "Ses bir dalgadır", "proof": "Ses, havada titreşimle yayılan bir dalgadır.", "source": "Ses"}],
    )
    desc_real = upload.build_description(realistic_script, "reels", cfg)
    checks["kaynakca_aciklama"] = (
        "Kanıtlar:" in desc_real and "Kaynakça:" in desc_real
        and "https://tr.wikipedia.org/wiki/Ses" in desc_real
        and "#reels" in desc_real.splitlines()[-1]
    )
    fiction_script = dict(script, mode="fiction")
    checks["kurgu_notu"] = "hayal ürünü" in upload.build_description(fiction_script, "reels", cfg).lower()
    story_script = dict(
        script,
        mode="story",
        story={"series_title": "Kayıp Şehir", "episode_number": 3, "episode_title": "Kapı", "summary": "Özet"},
    )
    story_title = upload.build_title(story_script, "reels", cfg)
    story_desc = upload.build_description(story_script, "reels", cfg)
    checks["hikaye_basligi"] = "Bölüm 3" in story_title and len(story_title) <= 150
    checks["hikaye_aciklama"] = "Kayıp Şehir — Bölüm 3" in story_desc

    # 6) Kapak boyutu (format boyutuna eşit)
    from PIL import Image

    with Image.open(thumb) as im:
        checks["kapak_boyutu"] = im.size == (width, height)
    with Image.open(thumb_blur) as im:
        checks["kapak_bulanik_boyutu"] = im.size == (width, height)

    result = {
        "final": str(final),
        "thumb": str(thumb),
        "thumb_blur": str(thumb_blur),
        "kind": kind,
        "format": f"{width}x{height}@{fps}",
        "duration_seconds": round(final_duration, 2),
        "scene_count": len(scenes),
        "words": sum(len(w) for w in words_per_scene),
        "subtitle_cues": dialogue_count,
        "size_mb": round(final.stat().st_size / 1e6, 2),
        "checks": checks,
    }
    (workdir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(result, ensure_ascii=False, indent=2))
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        print("BAŞARISIZ KONTROLLER:", ", ".join(failed))
        return 1
    print("TÜM KONTROLLER GEÇTİ")
    return 0


def _text_card(text: str, width: int, height: int, path: Path, seed: int = 0) -> Path:
    from src import visuals

    return visuals.text_card(text, width, height, path, seed=seed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
