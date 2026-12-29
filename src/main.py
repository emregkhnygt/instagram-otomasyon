"""Ana orkestratör: konu -> senaryo -> ses -> görsel -> kurgu -> Instagram yayın.

İçerik türleri:
  * realistic : gerçekçi — Wikipedia'dan doğrulanmış kaynaklar toplanır, senaryoya
                kanıt + kaynakça eklenir, açıklamada kaynak listesi olur
  * fiction   : hayal ürünü — kurgu; açıklamada kurgu notu
  * story     : hikâye serisi — state/stories.json'daki önceki bölümler, karakterler
                ve dünya kuralları otomatik olarak LLM'e verilir; bölüm sonunda kaydedilir
  * auto      : trend motoru karar verir (çoğunlukla gerçekçi, arada hayal ürünü)

Formatlar:
  * reels  : 9:16 dikey, 1080x1920, kısa (15-90 sn)
  * feed   : 1:1 kare, 1080x1080, daha uzun (5-7 dk)

Bulut: durum dosyaları repoda (state/), video + kapak + senaryo ayrıca Google Drive'a yedeklenir.

Video Instagram'a doğrudan dosya olarak gönderilir (upload.py, resumable upload).
Yayın başarısız olursa senaryo ve MP4 saklanır, konu ve hikâye bölümü harcanmaz,
çalışma hata koduyla biter.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import assemble, audiofx, llm, music, subtitles, thumbnail, trends, tts, upload, visuals
from . import sources as sources_mod
from . import state as state_mod
from . import storage as storage_mod
from . import story as story_mod
from .config import (
    OUTPUT_DIR,
    ROOT,
    STATE_DIR,
    env,
    load_config,
    setup_logging,
    tz_of,
    video_cfg,
)

log = logging.getLogger("main")

TAIL_REELS = 0.22
TAIL_FEED = 0.45
ARCHIVE_KEEP = 200
TOPIC_TRIES = 3


def _fmt_ts(seconds: float) -> str:
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Instagram otomasyonu üretim hattı")
    parser.add_argument("--type", choices=["reels", "feed"], required=True, help="Video türü")
    parser.add_argument("--topic", default=None, help="Bu çalışma için konu (kuyruğu/trendi atlar)")
    parser.add_argument(
        "--content-type",
        choices=list(llm.VALID_MODES) + ["auto"],
        default=None,
        help="İçerik türü (varsayılan: config.yaml content.type)",
    )
    parser.add_argument(
        "--series",
        default=None,
        help="Hikâye serisi kimliği; 'new' = yeni seri, boş = en son seri",
    )
    parser.add_argument("--directive", default=None, help="Hikâye bölümü için yönlendirme")
    parser.add_argument("--force", action="store_true", help="Kontrolleri atla ve üret")
    parser.add_argument("--dry-run", action="store_true", help="Yükleme yapma, sadece üret")
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args(argv)


# --------------------------------------------------------------------------
# İçerik türü
# --------------------------------------------------------------------------

def _resolve_mode(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    """İçerik türünü belirle: CLI > ortam değişkeni > config > auto (zar)."""
    default = str((cfg.get("content") or {}).get("type") or "auto").strip().lower()
    cli = getattr(args, "content_type", None)
    env_value = (env("CONTENT_TYPE") or "").strip().lower()
    chosen = (cli or env_value or default).strip().lower()
    if chosen not in ("auto", "realistic", "fiction", "story"):
        chosen = "auto"
    if chosen != "auto":
        log.info("İçerik türü: %s", chosen)
        return chosen

    try:
        chance = float((cfg.get("trends") or {}).get("scifi_chance", 0.25))
    except (TypeError, ValueError):
        chance = 0.25
    chance = max(0.0, min(1.0, chance))
    roll = random.random()
    mode = "fiction" if roll < chance else "realistic"
    log.info("İçerik türü otomatik: %s (zar %.2f / bilim kurgu şansı %.2f)", mode, roll, chance)
    return mode


# --------------------------------------------------------------------------
# Konu seçimi
# --------------------------------------------------------------------------

def _pick_topic(
    args: argparse.Namespace,
    st: dict[str, Any],
    cfg: dict[str, Any],
    kind: str,
    mode: str = "realistic",
) -> tuple[str, str, dict[str, Any]]:
    """(konu, kaynak, ek bilgi) döndür.

    kaynak: manual | trend | curiosity | scifi | queue | generated
    """
    manual = (args.topic or env("TOPIC_OVERRIDE") or "").strip()
    if manual:
        return manual, "manual", {}

    tcfg = cfg.get("trends", {}) or {}
    trends_on = bool(tcfg.get("enabled", True))
    prefer_trends = bool(tcfg.get("prefer_over_queue", True))
    avoid = state_mod.recent_topics(st, 30)

    signals: list[dict[str, Any]] = []
    if trends_on:
        signals = trends.fetch_trends(cfg)
        log.info("Güncel trend sinyali: %d", len(signals))

    def _from_trends() -> tuple[str, str, dict[str, Any]] | None:
        try:
            meta = llm.generate_trend_topic(cfg, kind, signals, avoid=avoid, mode=mode)
        except Exception as exc:  # noqa: BLE001
            log.warning("Trend tabanlı konu üretilemedi: %s", exc)
            return None
        angle = str(meta.get("angle") or "curiosity")
        source = angle if angle in ("trend", "curiosity", "scifi") else "trend"
        return meta["topic"], source, meta

    if trends_on and prefer_trends:
        picked = _from_trends()
        if picked:
            return picked

    # Kuyruk gerçekçi konular için anlamlı; hayal ürünü seçildiyse kuyruğu atla.
    if mode == "realistic":
        queued = state_mod.next_topic(st)
        if queued:
            return queued, "queue", {}

    if trends_on and not prefer_trends:
        picked = _from_trends()
        if picked:
            return picked

    log.info("Yeni konu üretiliyor (mod: %s)", mode)
    return llm.generate_topic(cfg, avoid=avoid, mode=mode), "generated", {}


class YetersizKaynak(RuntimeError):
    """Gerçekçi video için yeterli doğrulanmış kaynak yok."""


def _min_sources(cfg: dict[str, Any]) -> int:
    try:
        return max(1, int((cfg.get("content") or {}).get("min_sources", 2) or 2))
    except (TypeError, ValueError):
        return 2


def _research(topic: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    queries, queries_en = llm.suggest_source_queries(topic, cfg)
    return sources_mod.fetch_research(topic, cfg, queries=queries, queries_en=queries_en)


def _pick_sourced_topic(
    args: argparse.Namespace,
    st: dict[str, Any],
    cfg: dict[str, Any],
    kind: str,
) -> tuple[str, str, dict[str, Any], list[dict[str, Any]]]:
    """Gerçekçi mod: kaynağı bulunan bir konu seç. Elle verilen konu değiştirilmez."""
    needed = _min_sources(cfg)
    trial = dict(st, used_topics=list(st.get("used_topics") or []))
    best: tuple[str, str, dict[str, Any], list[dict[str, Any]]] | None = None
    for attempt in range(1, TOPIC_TRIES + 1):
        topic, source, meta = _pick_topic(args, trial, cfg, kind, "realistic")
        research = _research(topic, cfg)
        log.info("Konu denemesi %d: '%s' -> %d ilgili kaynak", attempt, topic, len(research))
        if best is None or len(research) > len(best[3]):
            best = (topic, source, meta, research)
        if len(research) >= needed or source == "manual":
            break
        trial["used_topics"].append(topic)
    assert best is not None
    return best


def _prepare_story(
    args: argparse.Namespace,
    st: dict[str, Any],
    cfg: dict[str, Any],
    kind: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, str, str, str]:
    """Hikâye serisini bul (veya yenisini kur) ve LLM bağlamını hazırla.

    Dönüş: (stories_data, series, story_ctx, topic, topic_source, directive, trend_ref)
    """
    data = story_mod.load_stories()
    manual = (args.topic or env("TOPIC_OVERRIDE") or "").strip()
    directive = (args.directive or env("STORY_DIRECTIVE") or "").strip()
    series_arg = (args.series or env("STORY_SERIES") or "").strip()
    cfg_series = str((cfg.get("story") or {}).get("active_series") or "").strip()

    want_new = series_arg.lower() in ("new", "yeni", "__new")
    series: dict[str, Any] | None = None
    if not want_new:
        wanted = series_arg or cfg_series
        series = story_mod.find_series(data, wanted) if wanted else story_mod.latest_series(data)
        if wanted and series is None:
            log.warning("Hikâye serisi bulunamadı: '%s' — en son seriye dönülüyor", wanted)
            series = story_mod.latest_series(data)

    trend_ref = ""
    if series is None:
        # Yeni seri: öncül = kullanıcının verdiği konu ya da trend/LLM önerisi
        premise = manual
        if not premise:
            signals: list[dict[str, Any]] = []
            if bool((cfg.get("trends") or {}).get("enabled", True)):
                signals = trends.fetch_trends(cfg)
            try:
                meta = llm.generate_trend_topic(
                    cfg, kind, signals, avoid=state_mod.recent_topics(st, 20), mode="story"
                )
                premise = str(meta.get("topic") or "").strip()
                trend_ref = str(meta.get("trend_ref") or "")
            except Exception as exc:  # noqa: BLE001
                log.warning("Hikâye öncülü trendlerden üretilemedi: %s", exc)
            if not premise:
                premise = llm.generate_topic(cfg, avoid=state_mod.recent_topics(st, 20), mode="story")
        series = story_mod.new_series(premise, data, kind=kind)
        topic = premise
        topic_source = "story_new"
    else:
        # Mevcut seri devam ediyor: kullanıcı konu yazdıysa bu bölüm için yönlendirme say
        if manual and not directive:
            directive = manual
        ctx_peek = story_mod.story_context(series, directive)
        series_title = str(ctx_peek.get("series_title") or "").strip() or "Hikâye"
        topic = f"{series_title} — Bölüm {ctx_peek.get('episode_number')}"
        topic_source = "story_continue"

    ctx = story_mod.story_context(series, directive)
    return data, series, ctx, topic, topic_source, directive, trend_ref


# --------------------------------------------------------------------------
# Yardımcılar
# --------------------------------------------------------------------------

def _thumbnail_background(
    scene_visuals: list[dict[str, Any]],
    workdir: Path,
    cfg: dict[str, Any],
) -> tuple[Path | None, float]:
    """Kapak için (arka plan yolu, bulanıklık) seç.

    Öncelik: AI görsel -> stok video karesi -> yazı kartı (bulanıklaştırılır).
    """
    for source in ("ai", "stock"):
        for visual in scene_visuals:
            if visual.get("source") != source:
                continue
            if visual["kind"] == "video":
                frame_path = workdir / "thumb-bg.jpg"
                try:
                    assemble.extract_frame(visual["path"], 0.5, frame_path)
                    return frame_path, 0.0
                except Exception as exc:  # noqa: BLE001
                    log.warning("Stok videodan kapak karesi alınamadı: %s", exc)
                    continue
            return visual["path"], 0.0

    for visual in scene_visuals:
        if visual.get("source") == "text":
            blur = float((cfg.get("thumbnail") or {}).get("blur_text_bg", 16))
            return visual["path"], blur
    return None, 0.0


def _build_chapters(scenes: list[dict], scene_starts: list[float]) -> list[tuple[str, str]]:
    chapters: list[tuple[str, str]] = []
    for index, (scene, start) in enumerate(zip(scenes, scene_starts)):
        label = (scene.get("text_overlay") or "").strip()
        if not label:
            words = scene["narration"].split()
            label = " ".join(words[:6]).rstrip(".,!?") + "…"
        label = label[:55]
        stamp = "0:00" if index == 0 else _fmt_ts(start)
        chapters.append((stamp, label))
    return chapters


def _scene_notes(mode: str, script: dict[str, Any]) -> list[str]:
    """Videonun sol üstünde görünecek küçük etiketler (kaynak / kurgu / bölüm)."""
    count = len(script.get("scenes") or [])
    if count == 0:
        return []
    if mode == "realistic":
        return [str(scene.get("source_note") or "").strip() for scene in script["scenes"]]
    if mode == "fiction":
        return ["Hayal ürünü — kurgu"] + [""] * (count - 1)
    if mode == "story":
        meta = script.get("story") if isinstance(script.get("story"), dict) else {}
        series_title = str(meta.get("series_title") or "").strip()
        ep_no = meta.get("episode_number") or 1
        label = f"Hikâye • {series_title} — Bölüm {ep_no}" if series_title else f"Hikâye — Bölüm {ep_no}"
        return [label[:56]] + [""] * (count - 1)
    return [""] * count


def _write_archive(stamp: str, kind: str, bundle: dict[str, Any]) -> Path:
    archive_dir = STATE_DIR / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    path = archive_dir / f"{stamp}-{kind}.json"
    path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    files = sorted(archive_dir.glob("*.json"))
    for old in files[:-ARCHIVE_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass
    return path


# --------------------------------------------------------------------------
# Ana akış
# --------------------------------------------------------------------------

def run(args: argparse.Namespace) -> int:
    cfg = load_config()
    tz = tz_of(cfg)
    now = datetime.now(tz)
    kind = args.type

    if not args.force:
        # Instagram'da gün bazlı kısıtlama yok, her gün üretilebilir.
        # --force bayrağı sadece kontrolleri atlamak için.
        pass

    if not args.dry_run:
        # Instagram kimlik bilgilerini baştan kontrol et.
        for name in ("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_ACCOUNT_ID"):
            env(name, required=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    workdir = OUTPUT_DIR / f"{kind}-{stamp}"
    scenes_dir = workdir / "scenes"
    scenes_dir.mkdir(parents=True, exist_ok=True)

    vcfg = video_cfg(cfg, kind)
    width, height, fps = vcfg["width"], vcfg["height"], vcfg["fps"]

    # ------------------------------------------------------ içerik türü + konu
    mode = _resolve_mode(args, cfg)
    st = state_mod.load_state()

    story_data: dict[str, Any] | None = None
    series: dict[str, Any] | None = None
    story_ctx: dict[str, Any] | None = None
    directive = ""
    trend_ref = ""
    topic_meta: dict[str, Any] = {}
    research: list[dict[str, Any]] = []

    if mode == "story":
        (
            story_data,
            series,
            story_ctx,
            topic,
            topic_source,
            directive,
            story_trend_ref,
        ) = _prepare_story(args, st, cfg, kind)
        trend_ref = story_trend_ref
        topic_meta = {"angle": "story", "trend_ref": trend_ref}
        log.info("Konu (%s): %s", topic_source, topic)
        log.info(
            "Hikâye serisi: '%s' — Bölüm %s (%s)",
            story_ctx.get("series_title") or series.get("premise"),
            story_ctx.get("episode_number"),
            "yeni seri" if story_ctx.get("new_series") else "devam",
        )
        last = story_ctx.get("last_episode") or None
        if isinstance(last, dict):
            log.info(
                "Önceki bölüm: %s — kanca: %s",
                last.get("title") or last.get("number"),
                str(last.get("ending_hook") or "")[:160],
            )
        if directive:
            log.info("Hikâye yönlendirmesi: %s", directive)
    else:
        if mode == "realistic":
            topic, topic_source, topic_meta, research = _pick_sourced_topic(args, st, cfg, kind)
        else:
            topic, topic_source, topic_meta = _pick_topic(args, st, cfg, kind, mode)
        trend_ref = str(topic_meta.get("trend_ref") or "")
        log.info("Konu (%s): %s", topic_source, topic)

    # ---------------------------------------------------------------- senaryo
    script = llm.generate_script(
        topic,
        kind,
        cfg,
        trend_ref=trend_ref,
        mode=mode,
        story=story_ctx,
        directive=directive,
        research=research,
    )
    if mode == "realistic" and len(script.get("sources") or []) < _min_sources(cfg):
        message = (
            f"'{topic}' için {len(script.get('sources') or [])} ilgili kaynak bulundu, en az "
            f"{_min_sources(cfg)} gerekiyor (config.yaml > content.min_sources)."
        )
        if bool((cfg.get("content") or {}).get("require_min_sources", False)) and not args.dry_run:
            raise YetersizKaynak(message + " content.require_min_sources açık: video yayına gönderilmedi.")
        log.warning("%s Kaynak durumu açıklamada belirtilecek.", message)
        script["sources_insufficient"] = True
    (workdir / "script.json").write_text(
        json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ------------------------------------------------------------------ ses
    account = cfg.get("account", {})
    voice = account.get("voice", "tr-TR-EmelNeural")
    pitch = account.get("pitch", "+0Hz")
    rate = account.get("voice_rate_reels" if kind == "reels" else "voice_rate_feed", "+0%")
    language = (account.get("language", "tr-TR") or "tr-TR").split("-")[0]
    tail = TAIL_REELS if kind == "reels" else TAIL_FEED
    voice_fx_on = bool((cfg.get("voice_fx") or {}).get("enabled", True))

    # --------------------------------------------------------- sahne döngüsü
    scene_words: list[list[tuple[float, float, str]]] = []
    scene_audio: list[Path] = []
    scene_tails: list[float] = []
    scene_clips: list[Path] = []
    scene_visuals: list[dict[str, Any]] = []
    scene_durations: list[float] = []

    total_scenes = len(script["scenes"])
    for index, scene in enumerate(script["scenes"]):
        log.info("--- Sahne %d/%d ---", index + 1, total_scenes)

        text = scene["narration"].strip()
        audio_path = scenes_dir / f"scene-{index:02d}.wav"
        words = tts.synthesize(
            text,
            voice,
            rate,
            audio_path,
            language=language,
            pitch=pitch,
            cfg=cfg,
        )
        if voice_fx_on:
            fx_path = scenes_dir / f"scene-{index:02d}-fx.wav"
            audio_path = audiofx.apply_voice_fx(audio_path, fx_path, cfg)
        audio_duration = tts.probe_duration(audio_path)
        clip_duration = audio_duration + tail

        if kind == "feed":
            word_count = len(text.split())
            log.info("Ses: %.1fs (%d kelime)", audio_duration, word_count)

        visual = visuals.fetch_scene_visual(scene, index, width, height, scenes_dir, cfg)
        clip_path = scenes_dir / f"clip-{index:02d}.mp4"
        assemble.build_scene_clip(visual, clip_duration, clip_path, width, height, fps, index)

        scene_words.append(words)
        scene_audio.append(audio_path)
        scene_tails.append(tail)
        scene_clips.append(clip_path)
        scene_visuals.append(visual)
        scene_durations.append(clip_duration)

    # Zaman çizelgesi
    scene_starts: list[float] = []
    cursor = 0.0
    for duration in scene_durations:
        scene_starts.append(cursor)
        cursor += duration
    total_duration = cursor
    scene_ends = [
        scene_starts[i] + scene_durations[i] - 0.15 for i in range(len(scene_durations))
    ]
    log.info("Toplam süre: %.1f s (%d sahne)", total_duration, total_scenes)

    max_seconds = vcfg.get("target_seconds", 60) * 1.6
    if total_duration > max_seconds:
        log.warning("Video hedeflenenden uzun: %.0fs > %.0fs", total_duration, max_seconds)

    # ------------------------------------------------------------ birleştirme
    silent_video = assemble.concat_clips(
        scene_clips, workdir / "video-silent.mp4", width, height, fps
    )
    voice_audio = assemble.concat_audio(scene_audio, scene_tails, workdir / "voice.wav")

    ass_path: Path | None = None
    if cfg.get("subtitles", {}).get("enabled", True):
        ass_path = subtitles.build_ass(
            scene_words,
            scene_starts,
            cfg,
            kind,
            width,
            height,
            workdir / "subs.ass",
            scene_notes=_scene_notes(mode, script),
            scene_ends=scene_ends,
        )

    final_audio = voice_audio
    if cfg.get("music", {}).get("enabled", True):
        music_path = music.build_music(total_duration, workdir / "music.wav")
        final_audio = assemble.mix_audio(
            voice_audio, music_path, workdir / "mix.wav",
            float(cfg.get("music", {}).get("volume", 0.07)), total_duration,
        )

    final_video = assemble.finalize(
        silent_video, final_audio, ass_path, workdir / "final.mp4", total_duration, kind
    )
    final_size_mb = final_video.stat().st_size / 1e6
    log.info("Video hazır: %s (%.1f MB, %.1f s)", final_video.name, final_size_mb, total_duration)

    # -------------------------------------------------------------- kapak
    bg_source, bg_blur = _thumbnail_background(scene_visuals, workdir, cfg)
    thumb_path = thumbnail.make_thumbnail(
        script["title"], bg_source, workdir / "thumb.jpg", blur=bg_blur,
        width=width, height=height,
    )

    # ------------------------------------------------------- zamanlama + yayın
    # Instagram Graph API'de publishAt yok; workflow çalıştığında hemen yayınlanır.
    # Eğer --publish-at verilirse (gelecekte), şimdilik not edilip sadece loglanır.
    publish_iso = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    log.info(
        "Yayın zamanı: %s (İstanbul) / %s (UTC) — Instagram hemen yayınlar",
        now.strftime("%d.%m.%Y %H:%M"),
        publish_iso,
    )

    if kind == "feed":
        script["_chapters"] = _build_chapters(script["scenes"], scene_starts)

    video_id = None
    if args.dry_run:
        log.info("DRY-RUN: yükleme atlandı. Çıktı: %s", final_video)
    else:
        video_id = upload.upload_video(final_video, script, kind, cfg, publish_iso, thumb_path)

    # ---------------------------------------------------- bulut arşivi + Drive
    bundle: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "mode": mode,
        "topic": topic,
        "topic_source": topic_source,
        "topic_angle": topic_meta.get("angle"),
        "trend_ref": trend_ref or topic_meta.get("trend_ref") or "",
        "title": script.get("title"),
        "description": upload.build_description(script, kind, cfg),
        "tags": upload.build_tags(script, cfg),
        "hashtags": upload.build_hashtags(script, kind, cfg),
        "publish_at_utc": publish_iso,
        "video_id": video_id,
        "instagram_url": upload.instagram_url(video_id, kind) if video_id else None,
        "duration_seconds": round(total_duration, 1),
        "scenes": script.get("scenes") or [],
        "sources": script.get("sources") or [],
        "evidence": script.get("evidence") or [],
        "story": script.get("story"),
        "story_series_id": series.get("id") if series else None,
        "directive": directive or None,
    }

    drive_info: dict[str, Any] | None = None
    archive_rel: str | None = None
    if not args.dry_run:
        drive_info = storage_mod.backup_to_drive(
            final_video,
            thumb_path,
            bundle,
            kind,
            publish_iso,
            video_id=video_id,
            cfg=cfg,
        )
        if drive_info:
            bundle["drive"] = drive_info
            log.info("Bulut yedeği: %s", drive_info.get("link") or drive_info.get("video_id"))
        archive_path = _write_archive(stamp, kind, bundle)
        archive_rel = str(archive_path.relative_to(ROOT)).replace("\\", "/")
        log.info("Senaryo arşivi: %s", archive_rel)
        if not video_id:
            # Yayınlanmayan konu kullanılmış, bölüm yayınlanmış sayılmaz; sonraki çalışma tekrar dener.
            log.error("Video üretildi ama Instagram'da yayınlanamadı; nedeni yukarıdaki hata satırında.")
            return 1

    # ------------------------------------------------- hikâye devamlılığı kaydı
    if mode == "story" and series is not None and story_data is not None and not args.dry_run:
        story_mod.record_episode(
            series,
            script.get("story"),
            kind=kind,
            topic=topic,
            title=script.get("title") or topic,
            video_id=video_id,
            publish_at_utc=publish_iso,
            status="uploaded",
            archive_path=archive_rel,
            duration_seconds=round(total_duration, 1),
            description=script.get("description") or "",
        )
        if story_mod.find_series(story_data, str(series.get("id") or "")) is None:
            story_data.setdefault("stories", []).append(series)
        story_mod.save_stories(story_data)
        log.info(
            "Hikâye hafızası güncellendi: '%s' — Bölüm %s kaydedildi",
            series.get("title"), story_mod.next_episode_number(series) - 1,
        )

    # ---------------------------------------------------------------- durum
    story_meta = script.get("story") if isinstance(script.get("story"), dict) else None
    state_mod.mark_topic(st, topic)
    state_mod.record_video(
        st,
        {
            "type": kind,
            "mode": mode,
            "topic": topic,
            "topic_source": topic_source,
            "topic_angle": topic_meta.get("angle"),
            "trend_ref": trend_ref or topic_meta.get("trend_ref"),
            "title": script["title"],
            "video_id": video_id,
            "url": upload.instagram_url(video_id, kind) if video_id else None,
            "publish_at_utc": publish_iso,
            "duration_seconds": round(total_duration, 1),
            "scenes": total_scenes,
            "dry_run": bool(args.dry_run),
            "sources_count": len(script.get("sources") or []),
            "evidence_count": len(script.get("evidence") or []),
            "sources": script.get("sources") or [],
            "story": (
                {
                    "series_id": series.get("id") if series else None,
                    "series_title": story_meta.get("series_title"),
                    "episode_number": story_meta.get("episode_number"),
                    "episode_title": story_meta.get("episode_title"),
                }
                if story_meta and mode == "story"
                else None
            ),
            "drive_link": drive_info.get("link") if drive_info else None,
            "archive_path": archive_rel,
        },
    )
    state_mod.save_state(st)

    log.info("=" * 60)
    log.info("Bitti! Başlık: %s", script["title"])
    if mode == "realistic":
        log.info("Kanıt: %d | Kaynak: %d", len(script.get("evidence") or []), len(script.get("sources") or []))
        for source in (script.get("sources") or [])[:5]:
            log.info("  Kaynak: %s — %s", source.get("title"), source.get("url"))
    if video_id:
        log.info("Instagram: %s", upload.instagram_url(video_id, kind))
        log.info("Yayın: %s (İstanbul)", now.strftime("%d.%m.%Y %H:%M"))
    log.info("Kuyrukta kalan konu: %d", state_mod.remaining_topics(st))
    log.info("=" * 60)
    return 0


def main() -> None:
    args = _parse_args()
    setup_logging(args.verbose)
    try:
        code = run(args)
    except Exception:
        log.exception("Üretim başarısız oldu")
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()