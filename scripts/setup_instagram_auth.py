"""Instagram Graph API token'ını doğrula, uzun yaşamlı yap ve GitHub secret'larına yaz.

Bu betiği kendi bilgisayarında çalıştırırsın. Gerekli değerler:
  * Uygulama kimliği / gizli anahtarı (Meta for Developers > Uygulaman > Ayarlar > Temel)
  * Kısa yaşamlı kullanıcı token'ı (Graph API Explorer'da `instagram_basic`,
    `instagram_content_publish`, `pages_show_list`, `pages_read_engagement` izinleriyle üretilir)
  * Opsiyonel: Instagram business/creator hesabının ID'si (verilmezse bağlı Facebook
    sayfaları üzerinden otomatik bulunur)

Betik:
  1. Kısa yaşamlı token'ı 60 günlük uzun yaşamlı token'a çevirir (app id + secret varsa)
  2. Instagram hesap ID'sini bulur ve token'ı `GET /{ig-user-id}` ile doğrular
  3. Değerleri `.env.instagram` dosyasına yazar (gitignore'da)
  4. `gh` CLI varsa `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_ACCOUNT_ID` ve (verildiyse)
     `INSTAGRAM_VIDEO_URL` secret'larını depoya ekler

Kullanım:
    python scripts/setup_instagram_auth.py --short-token EAAG... --app-id 123 --app-secret abc
    python scripts/setup_instagram_auth.py --short-token EAAG... --account-id 1789... --repo KULLANICI/instagram-otomasyon
    python scripts/setup_instagram_auth.py --short-token EAAG... --app-id 123 --app-secret abc --no-github
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

GRAPH = "https://graph.facebook.com/v18.0"
TOKEN_URL = f"{GRAPH}/oauth/access_token"


def _parse_repo_from_url(url: str) -> str | None:
    """git remote URL'sinden 'owner/repo' çıkarır."""
    match = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url.strip())
    if not match:
        return None
    return f"{match.group(1)}/{match.group(2)}"


def detect_repo(explicit: str | None = None) -> str | None:
    """Hedef GitHub deposunu belirler: --repo > git origin > gh repo view."""
    if explicit:
        return explicit.strip().strip("/")
    try:
        result = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        repo = _parse_repo_from_url(result.stdout)
        if repo:
            return repo
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        result = subprocess.run(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        candidate = result.stdout.strip()
        if result.returncode == 0 and "/" in candidate:
            return candidate
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def upload_secrets_gh(repo: str, values: dict[str, str]) -> tuple[bool, str]:
    """Değerleri `gh secret set` ile depoya yükler. Değerler stdin'den gider."""
    if not shutil.which("gh"):
        return False, "gh CLI bulunamadı"
    try:
        auth = subprocess.run(
            ["gh", "auth", "status"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"gh çalıştırılamadı: {exc}"
    if auth.returncode != 0:
        return False, "gh CLI giriş yapılmamış (önce: gh auth login)"

    for name, value in values.items():
        if not value:
            continue
        try:
            proc = subprocess.run(
                ["gh", "secret", "set", name, "--repo", repo],
                input=value,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"{name} yüklenemedi: {exc}"
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            reason = detail[-1] if detail else f"çıkış kodu {proc.returncode}"
            return False, f"{name} yüklenemedi: {reason}"
    return True, repo


def mask(value: str) -> str:
    if len(value) <= 6:
        return "****"
    return "…" + value[-4:]


def _graph_get(path: str, params: dict[str, str]) -> dict:
    import requests

    resp = requests.get(f"{GRAPH}/{path.lstrip('/')}", params=params, timeout=30)
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def _exchange_long_lived(short_token: str, app_id: str, app_secret: str) -> str:
    import requests

    resp = requests.get(
        TOKEN_URL,
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_token,
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Token değişimi başarısız (HTTP {resp.status_code}): {resp.text[:400]}")
    data = resp.json()
    token = str(data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError(f"Yanıtta access_token yok: {resp.text[:300]}")
    return token


def _discover_account_id(user_token: str) -> str:
    """Bağlı Facebook sayfaları üzerinden Instagram business hesap ID'sini bul."""
    data = _graph_get("me/accounts", {"fields": "name,instagram_business_account{id,username}", "access_token": user_token})
    for page in data.get("data") or []:
        ig = page.get("instagram_business_account") or {}
        if ig.get("id"):
            print(f"  Bağlı sayfa: {page.get('name')} -> @{ig.get('username', '?')}")
            return str(ig["id"])
    raise RuntimeError(
        "Instagram business hesabı bulunamadı. Facebook sayfasına bağlı bir Instagram business/creator "
        "hesabı olduğundan ve token'da pages_show_list + instagram_basic izinleri olduğundan emin ol; "
        "ya da --account-id ile elle ver."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Instagram Graph API token kurulumu")
    parser.add_argument("--short-token", required=True, help="Graph API Explorer'dan alınan kısa yaşamlı kullanıcı token'ı")
    parser.add_argument("--app-id", default="", help="Meta uygulama kimliği (uzun yaşamlı token değişimi için)")
    parser.add_argument("--app-secret", default="", help="Meta uygulama gizli anahtarı")
    parser.add_argument("--account-id", default="", help="Instagram business/creator hesap ID'si (boşsa otomatik bulunur)")
    parser.add_argument("--video-url", default="", help="Opsiyonel: INSTAGRAM_VIDEO_URL secret'ı (genel erişimli video adresi)")
    parser.add_argument("--repo", default=None, help="GitHub deposu (owner/repo). Verilmezse git origin'den bulunur.")
    parser.add_argument("--no-github", action="store_true", help="Secret'ları GitHub'a yükleme; sadece ekrana bas ve dosyaya yaz.")
    parser.add_argument("--skip-exchange", action="store_true", help="Uzun yaşamlı token değişimini atla (token zaten uzun ömürlüyse)")
    args = parser.parse_args()

    token = args.short_token.strip()
    if not token:
        print("HATA: --short-token boş olamaz.")
        return 1

    if args.skip_exchange or not args.app_id or not args.app_secret:
        if not args.skip_exchange:
            print("Not: --app-id / --app-secret verilmedi; token olduğu gibi kullanılacak (kısa ömürlü olabilir).")
    else:
        try:
            print("1) Token uzun yaşamlı hale getiriliyor…")
            token = _exchange_long_lived(token, args.app_id.strip(), args.app_secret.strip())
            print("   OK: uzun yaşamlı token alındı (~60 gün).")
        except Exception as exc:  # noqa: BLE001
            print(f"HATA: {exc}")
            return 1

    account_id = args.account_id.strip()
    try:
        if not account_id:
            print("2) Instagram hesap ID'si aranıyor…")
            account_id = _discover_account_id(token)
        print("3) Token ve hesap doğrulanıyor…")
        info = _graph_get(
            account_id,
            {"fields": "id,username,account_type", "access_token": token},
        )
        print(f"   OK: @{info.get('username', '?')} · {info.get('account_type', '?')} · id={info.get('id')}")
    except Exception as exc:  # noqa: BLE001
        print(f"HATA: {exc}")
        return 1

    values = {
        "INSTAGRAM_ACCESS_TOKEN": token,
        "INSTAGRAM_ACCOUNT_ID": account_id,
    }
    if args.video_url.strip():
        values["INSTAGRAM_VIDEO_URL"] = args.video_url.strip()

    out_path = Path(".env.instagram")
    out_path.write_text("".join(f"{name}={value}\n" for name, value in values.items()), encoding="utf-8")

    uploaded = False
    repo = None
    reason = "GitHub'a otomatik yükleme kapalı (--no-github)"
    if not args.no_github:
        repo = detect_repo(args.repo)
        if not repo:
            reason = "GitHub deposu belirlenemedi (--repo owner/repo ile belirt)"
        else:
            uploaded, detail = upload_secrets_gh(repo, values)
            if not uploaded:
                reason = detail

    print()
    print("=" * 66)
    if uploaded:
        print(f" BASARILI! Secret'lar GitHub deposuna yüklendi: {repo}")
        print("=" * 66)
        for name, value in values.items():
            print(f"{name:24s} = {mask(value)}  (yüklendi)")
        print("=" * 66)
        print("\nDeğerler güvenlik için ekrana tam basılmadı.")
        print(f"Bir yedek dosyası da burada: {out_path.resolve()} (gitignore'da, commit edilmez).")
        print("Kontrol: gh secret list --repo " + repo)
        print("\nHatırlatma: INSTAGRAM_VIDEO_URL her videoda güncel değilse boş bırakabilirsin;")
        print("o zaman video üretilir ama Instagram'a otomatik yüklenmez, MP4 yerelde kalır.")
    else:
        print(" BASARILI! GitHub Secret olarak eklenecek değerler:")
        print("=" * 66)
        for name, value in values.items():
            print(f"{name:24s} = {value}")
        print("=" * 66)
        print(f"\nOtomatik yükleme yapılamadı: {reason}")
        target = repo or "KULLANICI/instagram-otomasyon"
        print("Elle eklemek için: GitHub > Settings > Secrets and variables > Actions > New repository secret")
        print("ya da terminalde:")
        print(f"  gh secret set INSTAGRAM_ACCESS_TOKEN --repo {target}")
        print(f"  gh secret set INSTAGRAM_ACCOUNT_ID --repo {target}")
        if args.video_url.strip():
            print(f"  gh secret set INSTAGRAM_VIDEO_URL --repo {target}")
        print(f"Değerler '{out_path}' dosyasına da yazıldı (gitignore'da, commit edilmez). KİMSEYLE PAYLAŞMA.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
