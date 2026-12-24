"""Seslendirme — edge-tts (ücretsiz) + insanileştirme.

Sesin robotik duyulmaması için:
  * Metin cümlelere bölünür, her cümle ayrı sentezlenir
  * Her cümleye deterministik ama doğal görünen hız/perde varyasyonu uygulanır
  * Cümle aralarına nefes payı (kısa sessizlik) eklenir
  * Sonraki katmanda hafif bir ses işleme zinciri (EQ, kompresör, oda) uygulanır

Kelime zamanlamaları korunur; altyazılar bu sayede milimetrik oturur.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import re
import subprocess
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

SRT_TIME = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)

SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+")


def probe_duration(path: Path) -> float:
    """Medya dosyasının saniye cinsinden süresi."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe hatası ({path.name}): {result.stderr[-500:]}")
    return float(result.stdout.strip())


def _ffmpeg(cmd: list[str]) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError("ffmpeg (ses) hatası:\n" + "\n".join(result.stderr.splitlines()[-12:]))


def _clean_text(text: str) -> str:
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[*_#`>]+", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _parse_rate(rate: str) -> int:
    match = re.match(r"([+-]?\d+)%", rate or "+0%")
    return int(match.group(1)) if match else 0


def _parse_pitch(pitch: str) -> int:
    match = re.match(r"([+-]?\d+)Hz", pitch or "+0Hz")
    return int(match.group(1)) if match else 0


def split_sentences(text: str) -> list[str]:
    """Metni cümlelere böl; çok kısa parçaları öncekiyle birleştir."""
    parts = [p.strip() for p in SENTENCE_SPLIT.split(text) if p.strip()]
    merged: list[str] = []
    for part in parts:
        if merged and len(part) < 12:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged or [text]


def _seed_of(text: str) -> int:
    return int(hashlib.md5(text.encode("utf-8")).hexdigest()[:8], 16)


def _prosody(
    sentence: str,
    index: int,
    count: int,
    base_rate: int,
    base_pitch: int,
    hcfg: dict,
) -> tuple[str, str]:
    """Cümleye özgü, doğal görünen hız ve perde ayarı üret."""
    rate_jitter = int(hcfg.get("rate_jitter", 4))
    pitch_jitter = int(hcfg.get("pitch_jitter", 3))
    rng = random.Random(_seed_of(sentence))

    rate = base_rate + rng.randint(-rate_jitter, rate_jitter)
    pitch = base_pitch + rng.randint(-pitch_jitter, pitch_jitter)

    stripped = sentence.rstrip()
    if stripped.endswith("?"):
        pitch += 3
    elif stripped.endswith("!"):
        pitch += 2
        rate += 2

    # İlk cümle net ve dikkat çekici, son cümle sakin bir kapanış
    if count > 1:
        if index == 0:
            rate += 1
        elif index == count - 1:
            rate -= 2
            pitch -= 1

    rate = max(-25, min(25, rate))
    pitch = max(-12, min(12, pitch))
    return f"{rate:+d}%", f"{pitch:+d}Hz"


def _pause_for(sentence: str, index: int, count: int, hcfg: dict) -> float:
    """Cümle sonrası nefes payı (saniye). Son cümlede 0."""
    if index >= count - 1:
        return 0.0
    base = float(hcfg.get("sentence_pause", 0.30))
    jitter = float(hcfg.get("sentence_pause_jitter", 0.12))
    rng = random.Random(_seed_of("pause:" + sentence))
    pause = base + rng.uniform(-jitter, jitter)
    if sentence.rstrip().endswith(("?", "!")):
        pause += 0.08
    return max(0.05, pause)


async def _edge_stream(
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    audio_path: Path,
) -> list[tuple[float, float, str]]:
    """Tek parça edge-tts sentezi; (başlangıç, bitiş, kelime) listesi döndür."""
    import edge_tts

    communicate = edge_tts.Communicate(
        text, voice, rate=rate, pitch=pitch, boundary="WordBoundary"
    )
    submaker = edge_tts.SubMaker()
    words: list[tuple[float, float, str]] = []

    with audio_path.open("wb") as fh:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                fh.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                submaker.feed(chunk)
                start = chunk["offset"] / 1e7
                end = start + chunk["duration"] / 1e7
                words.append((start, end, chunk["text"]))

    if audio_path.stat().st_size < 1000:
        raise RuntimeError("edge-tts boş ses döndürdü")

    if not words:
        words = _parse_srt(submaker.get_srt())

    return words


def _parse_srt(srt: str) -> list[tuple[float, float, str]]:
    cues: list[tuple[float, float, str]] = []
    for block in re.split(r"\n\s*\n", srt.strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        match = SRT_TIME.search(block)
        if not match:
            continue
        g = [int(x) for x in match.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        text = " ".join(lines[2:]) if len(lines) > 2 else lines[-1]
        if text and not text.isdigit():
            cues.append((start, end, text))
    return cues


def _concat_parts(parts: list[Path], pauses: list[float], out_path: Path) -> None:
    """Cümle parçalarını aralarına sessizlik koyarak birleştir ve WAV yaz."""
    inputs: list[str] = []
    for part in parts:
        inputs += ["-i", str(part)]

    filters: list[str] = []
    for i, pause in enumerate(pauses):
        base = f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo"
        if pause > 0.001:
            filters.append(f"{base},apad=pad_dur={pause:.3f}[a{i}]")
        else:
            filters.append(f"{base}[a{i}]")
    concat_in = "".join(f"[a{i}]" for i in range(len(parts)))
    fc = ";".join(filters) + f";{concat_in}concat=n={len(parts)}:v=0:a=1[out]"

    _ffmpeg(
        [
            "ffmpeg", "-y", *inputs,
            "-filter_complex", fc, "-map", "[out]",
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
            str(out_path),
        ]
    )


def _to_wav(mp3_path: Path, wav_path: Path) -> None:
    _ffmpeg(
        [
            "ffmpeg", "-y", "-i", str(mp3_path),
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
            str(wav_path),
        ]
    )


def _humanized(
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    audio_path: Path,
    hcfg: dict,
) -> list[tuple[float, float, str]]:
    """Cümle cümle, değişken tonlamayla sentezle."""
    sentences = split_sentences(text)
    base_rate = _parse_rate(rate)
    base_pitch = _parse_pitch(pitch)

    with tempfile.TemporaryDirectory(prefix="tts-") as tmp:
        tmpdir = Path(tmp)
        parts: list[Path] = []
        pauses: list[float] = []
        all_words: list[tuple[float, float, str]] = []
        offset = 0.0

        for index, sentence in enumerate(sentences):
            s_rate, s_pitch = _prosody(sentence, index, len(sentences), base_rate, base_pitch, hcfg)
            part = tmpdir / f"part-{index:02d}.mp3"
            words = asyncio.run(_edge_stream(sentence, voice, s_rate, s_pitch, part))
            duration = probe_duration(part)

            for w_start, w_end, w_text in words:
                all_words.append((offset + w_start, offset + w_end, w_text))

            pause = _pause_for(sentence, index, len(sentences), hcfg) if len(sentences) > 1 else 0.0
            parts.append(part)
            pauses.append(pause)
            offset += duration + pause

        if len(parts) == 1:
            _to_wav(parts[0], audio_path)
        else:
            _concat_parts(parts, pauses, audio_path)

    return all_words


def _single(
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    audio_path: Path,
) -> list[tuple[float, float, str]]:
    with tempfile.TemporaryDirectory(prefix="tts-") as tmp:
        mp3 = Path(tmp) / "single.mp3"
        words = asyncio.run(_edge_stream(text, voice, rate, pitch, mp3))
        _to_wav(mp3, audio_path)
        return words


def _gtts_fallback(text: str, lang: str, audio_path: Path) -> list[tuple[float, float, str]]:
    """edge-tts çalışmazsa: Google Translate TTS + eşit dağıtılmış zamanlama."""
    from gtts import gTTS

    log.warning("edge-tts kullanılamadı, gTTS'e geçiliyor (kalite daha düşük)")
    with tempfile.TemporaryDirectory(prefix="tts-") as tmp:
        mp3 = Path(tmp) / "gtts.mp3"
        gTTS(text=text, lang=lang, slow=False).save(str(mp3))
        _to_wav(mp3, audio_path)

    duration = probe_duration(audio_path)
    words = text.split()
    if not words:
        return []
    step = duration / len(words)
    return [(i * step, (i + 1) * step, w) for i, w in enumerate(words)]


def synthesize(
    text: str,
    voice: str,
    rate: str,
    audio_path: Path,
    language: str = "tr",
    pitch: str = "+0Hz",
    cfg: dict | None = None,
) -> list[tuple[float, float, str]]:
    """Metni sese çevir (WAV yaz), kelime zamanlama listesi döndür."""
    text = _clean_text(text)
    if not text:
        raise ValueError("Seslendirilecek metin boş")

    hcfg = (cfg or {}).get("humanize", {})
    humanize_on = bool(hcfg.get("enabled", True))

    try:
        if humanize_on:
            return _humanized(text, voice, rate, pitch, audio_path, hcfg)
        return _single(text, voice, rate, pitch, audio_path)
    except Exception as exc:  # noqa: BLE001
        log.warning("edge-tts hatası: %s", exc)
        return _gtts_fallback(text, language, audio_path)