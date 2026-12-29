# Instagram Otomasyonu

Tam donanımlı Instagram içerik otomasyonu — Reels ve Feed videoları üretir, senaryo yazar, seslendirir, görsel üretir, montaj yapar ve Instagram'a yükler. YouTube otomasyonunun Instagram versiyonudur.

## Özellikler

- 🎬 **Reels (9:16 dikey, 1080x1920)** ve **Feed (1:1 kare, 1080x1080)** video üretimi
- 🧠 **İçerik türleri**: `realistic` (kanıt + kaynakça), `fiction` (hayal ürünü, kurgu notlu), `story` (bölümler arası devamlılık), `auto` (zar)
- 🤖 **Akıllı konu seçimi**: Google Trends, Google Haberler ve Wikipedia'dan güncel trendler
- 📝 **Senaryo üretimi**: Gemini veya OpenRouter ile (ücretsiz katman)
- 🔊 **Seslendirme**: edge-tts (ücretsiz, Türkçe, insan tarzı); cümle bazlı hız/perde varyasyonu ve ses işleme zinciri (EQ, kompresör, hafif oda)
- 🎨 **Görseller**: Pollinations AI görsel, Pexels stok video, yazı kartları
- 📝 **Altyazı**: Kelime bazlı, senkronize ASS altyazıları + kaynak/kurgu etiketi
- 📊 **Tam yönetim paneli**: `docs/index.html` — GitHub Pages üzerinde çalışır, tarayıcıdan repoyu yönetir
- 📖 **Hikâye serileri**: Bölümler arası devamlılık, karakter ve dünya kuralı hafızası
- ☁️ **Bulut yedeği**: Google Drive'a video, kapak ve senaryo JSON yedekleme
- 🔄 **GitHub Actions**: Zamanlanmış üretim (Reels, Feed, Trendler) + test workflow'u
- ✅ **Doğrulama araçları**: kurulum kontrolü, uçtan uca duman testi, pytest test paketi

## Kurulum

### 1. Depoyu klonla

```bash
git clone <repo-url>
cd instagram-otomasyon
```

### 2. Python ortamını hazırla

```bash
python -m venv .venv
.venv\Scripts\activate  # Windows
# veya
source .venv/bin/activate  # Linux/Mac

pip install -r requirements.txt
```

### 3. ffmpeg kur

ffmpeg sistemde kurulu olmalı:

- Windows: `winget install ffmpeg` veya chocolatey
- Ubuntu/Debian: `sudo apt install ffmpeg fonts-dejavu-core`
- macOS: `brew install ffmpeg`

### 4. Ortam değişkenleri (GitHub Secrets)

Aşağıdaki secret'leri GitHub repo'sunda **Settings > Secrets and variables > Actions** bölümüne ekle:

| Secret | Açıklama |
|--------|----------|
| `GEMINI_API_KEY` | Google Gemini API anahtarı (ücretsiz) |
| `OPENROUTER_API_KEY` | OpenRouter API anahtarı (yedek LLM sağlayıcısı) |
| `INSTAGRAM_ACCESS_TOKEN` | Instagram Graph API erişim token'ı (zorunlu) |
| `INSTAGRAM_ACCOUNT_ID` | Instagram business/creator hesabı ID'si (zorunlu) |
| `INSTAGRAM_VIDEO_URL` | Normalde boş bırak: üretilen MP4 doğrudan gönderilir. Tanımlanırsa her seferinde bu sabit adresteki video yayınlanır |
| `PEXELS_API_KEY` | Pexels stok video API anahtarı (opsiyonel) |
| `POLLINATIONS_API_KEY` | Pollinations API anahtarı (opsiyonel, kota beklemesini azaltır) |
| `YOUTUBE_CLIENT_ID` | Google OAuth client ID (Drive yedeği için; YouTube'daki değer kullanılabilir) |
| `YOUTUBE_CLIENT_SECRET` | Google OAuth client secret |
| `YOUTUBE_REFRESH_TOKEN` | Google OAuth refresh token (`drive.file` kapsamlı) |

`GDRIVE_FOLDER_ID` bir **Variables** değeridir (Settings > Secrets and variables > Actions > Variables). Boşsa video, `config.yaml` içindeki `storage.drive_folder` adlı klasöre yedeklenir.

### 5. Instagram Graph API kurulumu

Instagram'a otomatik yükleme yapabilmek için:

1. [developers.facebook.com](https://developers.facebook.com) adresinden bir uygulama oluştur
2. Instagram Graph API'yi etkinleştir
3. Instagram hesabını business ya da creator hesabına geçir ve bir Facebook sayfasına bağla
4. `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement` izinlerini al
5. Kısa yaşamlı token'ı uzun yaşamlı token'a çevir (60 günlük) — bunu betikle yapabilirsin:

```bash
python scripts/setup_instagram_auth.py --short-token EAAG... --app-id 123 --app-secret abc
```

Betik token'ı uzun yaşamlıya çevirir, hesap ID'sini bulup doğrular, `.env.instagram` dosyasına yazar ve `gh` CLI varsa `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_ACCOUNT_ID` secret'larını depoya ekler. Token'lar ~60 günde dolar; süresi dolunca aynı betiği tekrar çalıştır.

### 6. İlk çalıştırma (test)

```bash
python scripts/check_setup.py            # araçlar, secret'lar, dosyalar, config özeti
python scripts/check_setup.py --verify   # + Instagram token'ını Graph API'de canlı doğrular
python scripts/smoke_test.py             # LLM ve Instagram olmadan montaj hattını uçtan uca dener
python -m pytest -q tests                # birim testleri (ağ/LLM gerektirmez)
```

`smoke_test.py` seslendirme (edge-tts), ses işleme, altyazı, sahne klipleri, müzik miksi, kapak (stok karesi ve bulanık yazı kartı) ve açıklama/hashtag/başlık kurallarını doğrular; sonuçları `output/smoke/result.json` dosyasına yazar.

Gerçek üretim (yükleme yok):

```bash
python -m src.main --type reels --dry-run
python -m src.main --type feed --dry-run --topic "Uzayda ses neden duyulmaz?"
```

`--dry-run` bayrağı yükleme yapmadan sadece videoyu üretir. Diğer seçenekler: `--content-type realistic|fiction|story|auto`, `--series new|<seri-id>`, `--directive "..."`, `--force`, `--verbose`.

Gerçek yükleme için (`INSTAGRAM_ACCESS_TOKEN` ve `INSTAGRAM_ACCOUNT_ID` gerekli; video herkese açık yayınlanır):

```bash
python -m src.main --type reels
```

### 7. Yönetim paneli

`docs/index.html` dosyasını GitHub Pages ile yayınla veya tarayıcıda doğrudan aç. GitHub Pages için: depo **Settings > Pages > Deploy from a branch > `main` / `/docs`**. Panel çalışmak için Ayarlar sekmesine **fine-grained GitHub token'ı** (Contents: Read and write, Actions: Read and write, Metadata: Read) ve depo bilgisini ister; token tarayıcının `localStorage`'ında tutulur.

- **Üret**: Yeni Reels veya Feed videosu üret (konu, içerik türü, hikâye serisi, test modu); workflow'u tetikler ve canlı izler
- **Kuyruk**: `topics.yaml` konu kuyruğunu liste veya ham YAML olarak düzenle
- **Trendler**: `state/trends.json` sinyallerini görüntüle, konu olarak kullan veya yenileme workflow'u tetikle
- **Hikâyeler**: Hikâye serilerini ve bölümlerini görüntüle, devam ettir veya yeni seri başlat
- **Geçmiş**: Üretim geçmişini filtrele, arşivdeki senaryoları (`state/archive/*.json`) görüntüle
- **Ayarlar**: GitHub bağlantısı, `config.yaml` alanları, ham YAML düzenleme, tema

## Dosya Yapısı

```
instagram-otomasyon/
├── config.yaml              # Ana yapılandırma
├── topics.yaml              # Konu kuyruğu
├── requirements.txt         # Python bağımlılıkları
├── .gitignore
├── README.md
├── src/
│   ├── __init__.py
│   ├── config.py            # Yapılandırma yardımcıları
│   ├── main.py              # Ana orkestratör
│   ├── upload.py            # Instagram Graph API yükleme (container + yayın)
│   ├── state.py             # Durum yönetimi (geçmiş, kuyruk)
│   ├── story.py             # Hikâye serisi devamlılığı
│   ├── sources.py           # Wikipedia araştırma ve doğrulama
│   ├── visuals.py           # AI görsel, stok video, yazı kartı
│   ├── assemble.py          # ffmpeg montaj
│   ├── audiofx.py           # Ses işleme (EQ, kompresör)
│   ├── fonts.py             # Yazı tipi keşfi
│   ├── tts.py               # Seslendirme (edge-tts)
│   ├── music.py             # Arka plan müziği
│   ├── subtitles.py         # ASS altyazı üretimi
│   ├── thumbnail.py         # Kapak görseli üretimi
│   ├── trends.py            # Trend sinyalleri
│   ├── llm.py               # Senaryo ve konu üretimi
│   └── storage.py           # Google Drive yedeği
├── scripts/
│   ├── check_setup.py       # Kurulum kontrolü
│   ├── smoke_test.py        # Uçtan uca duman testi
│   └── setup_instagram_auth.py  # Token doğrulama, uzun ömürlü yapma, secret yükleme
├── tests/
│   ├── test_kaynaklar.py        # Kaynakça/ilgililik ve minimum kaynak kuralları
│   └── test_repo_tutarlilik.py  # config ↔ panel ↔ workflow ↔ state tutarlılığı
├── assets/
│   ├── music/               # Telifsiz müzik dosyaları
│   └── fonts/               # Yazı tipi dosyaları
├── docs/
│   ├── index.html           # Yönetim paneli
│   └── .nojekyll            # GitHub Pages için
├── output/                  # Üretilen videolar (gitignore)
├── state/                   # Durum dosyaları (geçmiş, trendler, hikâyeler, arşiv)
│   └── archive/             # Son 200 üretimin senaryo + açıklama arşivi
└── .github/workflows/
    ├── reels.yml            # Reels üretim workflow'u
    ├── feed.yml             # Feed üretim workflow'u
    ├── trends.yml           # Trend güncelleme workflow'u
    └── tests.yml            # pytest workflow'u
```

## Workflow Zamanlaması

Tüm cron ifadeleri UTC'dir; saatler İstanbul (Europe/Istanbul) saatine göre yazılmıştır.

| Workflow | Zamanlama | Açıklama |
|----------|-----------|----------|
| `reels.yml` | Her gün 09:00 (06:00 UTC) | Reels üretir ve Instagram'a yükler |
| `feed.yml` | Çarşamba ve Cumartesi 14:00 (11:00 UTC) | Feed videosu üretir ve Instagram'a yükler |
| `trends.yml` | Günde 4 kez: 06:00, 12:00, 18:00, 00:00 | Trend sinyallerini günceller |
| `tests.yml` | `main`'e push ve pull request | `pytest` testlerini çalıştırır |

Üretim workflow'ları çalıştıktan sonra `state/` değişikliklerini depoya commit'ler; `output/*/script.json` ve `output/*/thumb.jpg` (opsiyonel olarak `final.mp4`) 3 günlük artifact olarak saklanır.

## Notlar

- Üretilen MP4 Instagram'a doğrudan gönderilir (resumable upload). Meta bu yolu Facebook Login for Business uygulamalarıyla sınırladığı için, kabul edilmezse video GitHub'da taslak bir release'e konur, Instagram kısa ömürlü adresten çeker ve taslak silinir. Graph API `publishAt` zamanlanmış yayınını desteklemez; container hazır olunca video hemen yayınlanır.
- `INSTAGRAM_ACCESS_TOKEN` ya da `INSTAGRAM_ACCOUNT_ID` yoksa zamanlanmış çalışmalar üretimi uyarıyla atlar; elle başlatılan gerçek çalışma ise hata verir (test modu secret istemez).
- Video üretilip yayınlanamazsa çalışma hatayla biter, konu ve hikâye bölümü harcanmaz; MP4 artifact'ta (ve mümkünse Drive'da) kalır.
- Reels videoları 9:16 (1080x1920), feed videoları 1:1 (1080x1080) formatında üretilir.
- Drive yedeği, `storage.drive_backup` açıkken ve `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` / `YOUTUBE_REFRESH_TOKEN` tanımlıyken devreye girer; tanımlı değilse sessizce atlanır.
- Yönetim paneli tamamen istemci tarafında (HTML/JS) çalışır; sunucu gerektirmez.
