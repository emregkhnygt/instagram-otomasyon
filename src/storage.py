"""Bulut depolama — üretilen videoyu Google Drive'a yedekler.

Bulut durumu zaten GitHub deposunda tutulur (history.json, trends.json,
stories.json, archive/*.json). Bu modül ek olarak MP4 + kapak + senaryo
JSON'unu Google Drive'a yükler.

Ek secret gerekmez: YOUTUBE_REFRESH_TOKEN hem Instagram yüklemesi hem
Drive yedeği için kullanılır (setup_youtube_auth.py `drive.file` iznini de
ister). Google Drive API projede etkin değilse ya da token'da Drive izni
yoksa uyarı verip sessizce atlanır; üretim aksamaz.

İsteğe bağlı: GDRIVE_FOLDER_ID ortam değişkeniyle hedef klasör seçilebilir.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

from .config import env

log = logging.getLogger(__name__)

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_MIME = "application/vnd.google-apps.folder"
DEFAULT_FOLDER = "Instagram Otomasyon Arşivi"
_TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def drive_enabled(cfg: dict[str, Any] | None) -> bool:
    scfg = ((cfg or {}).get("storage") or {})
    return bool(scfg.get("drive_backup", True))


def _slug(text: str, limit: int = 48) -> str:
    cleaned = unicodedata.normalize("NFKD", (text or "").translate(_TR_MAP))
    cleaned = cleaned.encode("ascii", "ignore").decode("ascii").lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    return cleaned[:limit].strip("-") or "video"


def _credentials():
    from google.oauth2.credentials import Credentials

    return Credentials(
        token=None,
        refresh_token=env("YOUTUBE_REFRESH_TOKEN", required=True),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=env("YOUTUBE_CLIENT_ID", required=True),
        client_secret=env("YOUTUBE_CLIENT_SECRET", required=True),
        scopes=[DRIVE_SCOPE],
    )


def _service(creds):
    from googleapiclient.discovery import build

    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _folder_id(service, name: str) -> str:
    safe = name.replace("\\", "\\\\").replace("'", "\\'")
    response = (
        service.files()
        .list(
            q=f"name='{safe}' and mimeType='{FOLDER_MIME}' and trashed=false",
            spaces="drive",
            fields="files(id,name)",
            pageSize=10,
        )
        .execute()
    )
    files = response.get("files") or []
    if files:
        return str(files[0]["id"])
    created = (
        service.files()
        .create(body={"name": name, "mimeType": FOLDER_MIME}, fields="id")
        .execute()
    )
    return str(created["id"])


def _upload_file(service, path: Path, name: str, folder_id: str, mimetype: str) -> dict[str, Any]:
    from googleapiclient.http import MediaFileUpload

    media = MediaFileUpload(str(path), mimetype=mimetype, resumable=True)
    return (
        service.files()
        .create(
            body={"name": name, "parents": [folder_id]},
            media_body=media,
            fields="id,name,webViewLink,size",
        )
        .execute()
    )


def _upload_bytes(service, data: bytes, name: str, folder_id: str, mimetype: str) -> dict[str, Any]:
    from googleapiclient.http import MediaInMemoryUpload

    media = MediaInMemoryUpload(data, mimetype=mimetype, resumable=False)
    return (
        service.files()
        .create(
            body={"name": name, "parents": [folder_id]},
            media_body=media,
            fields="id,name,webViewLink",
        )
        .execute()
    )


def backup_to_drive(
    video_path: Path,
    thumbnail_path: Path | None,
    bundle: dict[str, Any],
    kind: str,
    publish_utc: str,
    video_id: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Videoyu, kapağı ve senaryo paketini Drive klasörüne yükle.

    Başarılıysa {"folder_id", "video_id", "link", "thumb_id", "script_id"}
    döndürür; yapılandırma yoksa veya hata olursa None.
    """
    cfg = cfg or {}
    if not drive_enabled(cfg):
        log.info("Drive yedeği kapalı (storage.drive_backup: false)")
        return None
    if not (env("YOUTUBE_REFRESH_TOKEN") and env("YOUTUBE_CLIENT_ID") and env("YOUTUBE_CLIENT_SECRET")):
        log.warning("Drive yedeği atlandı: Google kimlik bilgileri tanımlı değil")
        return None

    scfg = cfg.get("storage") or {}
    folder_name = str(scfg.get("drive_folder") or DEFAULT_FOLDER)
    date_part = str(publish_utc or "")[:10] or "tarih"
    slug_source = str(bundle.get("title") or "")
    base = f"{date_part}_{kind}_{_slug(slug_source)}"

    try:
        service = _service(_credentials())
        folder_id = str(env("GDRIVE_FOLDER_ID") or "").strip() or _folder_id(service, folder_name)

        video = _upload_file(service, Path(video_path), f"{base}.mp4", folder_id, "video/mp4")
        log.info("Drive yedeği yüklendi: %s", video.get("webViewLink") or video.get("id"))

        thumb_id = None
        if thumbnail_path and Path(thumbnail_path).exists():
            try:
                thumb = _upload_file(service, Path(thumbnail_path), f"{base}_kapak.jpg", folder_id, "image/jpeg")
                thumb_id = thumb.get("id")
            except Exception as exc:  # noqa: BLE001
                log.warning("Drive kapak yüklenemedi: %s", exc)

        script_id = None
        try:
            payload = json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")
            script_file = _upload_bytes(service, payload, f"{base}_senaryo.json", folder_id, "application/json")
            script_id = script_file.get("id")
        except Exception as exc:  # noqa: BLE001
            log.warning("Drive senaryo dosyası yüklenemedi: %s", exc)

        return {
            "folder_id": folder_id,
            "video_id": video.get("id"),
            "link": video.get("webViewLink"),
            "thumb_id": thumb_id,
            "script_id": script_id,
        }
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        low = message.lower()
        if "insufficient" in low or "scope" in low or "accessnotconfigured" in low or "disabled" in low or "has not been used" in low:
            log.warning(
                "Drive yedeği atlandı (izin/API): %s — README'deki Google Drive API adımına bak.", message[:280]
            )
        else:
            log.warning("Drive yedeği yüklenemedi: %s", message[:280])
        return None