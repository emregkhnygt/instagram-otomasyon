"""ffmpeg ile montaj: sahne klipleri, birleştirme, ses miksajı, altyazı yakma.

Tüm işler yerelde ve ücretsiz yapılır. Hata mesajları ffmpeg stderr'inin
son kısmını içerir, böylece Actions loglarında teşhis kolay olur.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    log.debug("ffmpeg: %s", " ".join(str(c) for c in cmd[:8]) + " ...")
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=str(cwd) if cwd else None)
    if result.returncode != 0:
        raise RuntimeError(
            "ffmpeg hatası:\n" + "\n".join(result.stderr.splitlines()[-25:])
        )


def _filter_path(path: Path) -> str:
    """ffmpeg filtre grafiği içinde güvenli yol."""
    escaped = str(path.resolve()).replace("\\", "/").replace(":", "\\:")
    return f"'{escaped}'"


def probe(path: Path) -> float:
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
        raise RuntimeError(f"ffprobe hatası ({path.name}): {result.stderr[-400:]}")
    return float(result.stdout.strip())


# --------------------------------------------------------------------------
# Sahne klipleri
# --------------------------------------------------------------------------

def build_scene_clip(
    visual: dict[str, Any],
    duration: float,
    out_path: Path,
    width: int,
    height: int,
    fps: int,
    index: int,
) -> Path:
    """Görselden (foto veya video) tam süreli, doğru boyutlu bir klip üret."""
    duration = max(0.8, duration)

    if visual["kind"] == "video":
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},format=yuv420p"
        )
        _run(
            [
                "ffmpeg", "-y",
                "-stream_loop", "-1", "-i", str(visual["path"]),
                "-t", f"{duration:.3f}",
                "-vf", vf, "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-g", str(fps * 2),
                str(out_path),
            ]
        )
        return out_path

    # Fotoğraf: Ken Burns (yavaş zoom) efekti
    frames = max(1, int(round(duration * fps)))
    zoom_max = 1.14
    step = (zoom_max - 1.0) / frames
    if index % 2 == 0:
        zexpr = f"min(1.0+{step:.6f}*on,{zoom_max})"
    else:
        zexpr = f"max({zoom_max}-{step:.6f}*on,1.0)"

    up_w, up_h = width * 2, height * 2
    vf = (
        f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
        f"crop={up_w}:{up_h},"
        f"zoompan=z='{zexpr}':d=1:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )
    _run(
        [
            "ffmpeg", "-y",
            "-loop", "1", "-framerate", str(fps), "-i", str(visual["path"]),
            "-t", f"{duration:.3f}",
            "-vf", vf, "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-g", str(fps * 2),
            str(out_path),
        ]
    )
    return out_path


def extract_frame(video: Path, at_seconds: float, out_path: Path) -> Path:
    """Videodan tek kare çıkar (kapak arka planı için)."""
    _run(
        [
            "ffmpeg", "-y",
            "-ss", f"{max(0.0, at_seconds):.2f}",
            "-i", str(video),
            "-frames:v", "1", "-q:v", "2",
            str(out_path),
        ]
    )
    return out_path


def concat_clips(clips: list[Path], out_path: Path, width: int, height: int, fps: int) -> Path:
    """Klipleri sırayla birleştir. Hızlı yolu dene, olmazsa yeniden kodla."""
    list_file = out_path.parent / "concat-list.txt"
    list_file.write_text(
        "\n".join(f"file '{str(c.resolve()).replace(chr(92), '/')}'" for c in clips) + "\n",
        encoding="utf-8",
    )

    try:
        _run(
            [
                "ffmpeg", "-y", "-f", "concat", "-safe", "0",
                "-i", str(list_file),
                "-c", "copy", "-movflags", "+faststart",
                str(out_path),
            ]
        )
        return out_path
    except RuntimeError as exc:
        log.warning("Hızlı birleştirme başarısız, yeniden kodlanıyor: %s", str(exc).splitlines()[-1][:200])

    inputs: list[str] = []
    for clip in clips:
        inputs += ["-i", str(clip)]
    streams = "".join(f"[{i}:v:0]" for i in range(len(clips)))
    fc = f"{streams}concat=n={len(clips)}:v=1:a=0[v]"
    _run(
        [
            "ffmpeg", "-y", *inputs,
            "-filter_complex", fc, "-map", "[v]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(fps),
            "-movflags", "+faststart",
            str(out_path),
        ]
    )
    return out_path


# --------------------------------------------------------------------------
# Ses
# --------------------------------------------------------------------------

def concat_audio(segments: list[Path], tails: list[float], out_path: Path) -> Path:
    """Ses parçalarını, her birinin sonuna sessizlik ekleyerek birleştir.

    Böylece ses süresi toplam video süresiyle birebir eşleşir ve altyazı kaymaz.
    """
    inputs: list[str] = []
    for seg in segments:
        inputs += ["-i", str(seg)]

    parts: list[str] = []
    for i, tail in enumerate(tails):
        parts.append(
            f"[{i}:a]aresample=44100,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"apad=pad_dur={tail:.3f}[a{i}]"
        )
    concat_in = "".join(f"[a{i}]" for i in range(len(segments)))
    fc = ";".join(parts) + f";{concat_in}concat=n={len(segments)}:v=0:a=1[out]"

    _run(
        [
            "ffmpeg", "-y", *inputs,
            "-filter_complex", fc, "-map", "[out]",
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
            str(out_path),
        ]
    )
    return out_path


def mix_audio(voice: Path, music: Path, out_path: Path, music_volume: float, duration: float) -> Path:
    """Seslendirme ile müziği karıştır."""
    fc = (
        f"[1:a]volume={music_volume:.3f},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[m];"
        f"[0:a][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[out]"
    )
    _run(
        [
            "ffmpeg", "-y",
            "-i", str(voice), "-i", str(music),
            "-filter_complex", fc, "-map", "[out]",
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
            str(out_path),
        ]
    )
    return out_path


# --------------------------------------------------------------------------
# Final
# --------------------------------------------------------------------------

def finalize(
    video: Path,
    audio: Path,
    ass_path: Path | None,
    out_path: Path,
    duration: float,
    kind: str,
) -> Path:
    """Altyazıyı yak, baş/son karartması ekle, sesi birleştir ve encode et."""
    vf: list[str] = []
    if ass_path and ass_path.exists():
        vf.append(f"ass={_filter_path(ass_path)}")

    fade_in = 0.35 if kind == "reels" else 1.0
    fade_out = 0.45 if kind == "reels" else 1.2
    fade_out_start = max(0.0, duration - fade_out)

    vf.append(f"fade=t=in:st=0:d={fade_in}")
    vf.append(f"fade=t=out:st={fade_out_start:.2f}:d={fade_out}")

    af = f"afade=t=out:st={max(0.0, duration - 0.6):.2f}:d=0.6"

    _run(
        [
            "ffmpeg", "-y",
            "-i", str(video), "-i", str(audio),
            "-vf", ",".join(vf),
            "-af", af,
            "-c:v", "libx264", "-preset", "medium", "-crf", "19",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
            "-t", f"{duration:.3f}",
            "-movflags", "+faststart",
            str(out_path),
        ]
    )
    return out_path