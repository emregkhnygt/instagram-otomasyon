"""Gerçekçi içerik için kanıt ve kaynakça toplama / doğrulama.

Gerçekçi modda video mutlaka kanıt ve kaynakça ile gelmelidir. LLM'in
uydurma bağlantı üretmesini engellemek için:
  * Konu, madde adı gibi kısa aramalara bölünür; Wikipedia'dan gerçek maddeler çekilir
  * Başlığı aramayla örtüşmeyen maddeler atılır (Wikipedia araması konuyla ilgisiz
    maddeleri de döndürür: "El Nino ..." sorusu "Gürcüler" maddesini getirebiliyordu)
  * LLM'in önerdiği ek adresler açılıp okunur; açılmayan veya konudan söz etmeyenler atılır
  * Kaynakça en az `content.min_sources` doğrulanmış kaynakla tamamlanır

Hiçbiri ücretli değil, API anahtarı gerektirmez.
"""

from __future__ import annotations

import html
import logging
import re
import time
import unicodedata
import urllib.parse
from typing import Any

import requests

log = logging.getLogger(__name__)

UA = "instagram-otomasyon/1.0 (egitim ve arastirma amacli; https://github.com)"
WIKI_API = "https://{lang}.wikipedia.org/w/api.php"
WIKI_SUMMARY = "https://{lang}.wikipedia.org/api/rest_v1/page/summary/{title}"
WIKI_SKIP_PREFIXES = ("vikipedi:", "wikipedia:", "dosya:", "file:", "özel:", "special:", "tartışma:", "kategori:")


def _get(url: str, *, params: dict[str, Any] | None = None, timeout: float = 10.0, tries: int = 3) -> requests.Response:
    """Wikipedia isteği; 429/5xx yanıtında kısa bekleyip yeniden dener."""
    for attempt in range(tries):
        resp = requests.get(url, params=params, headers={"User-Agent": UA}, timeout=timeout)
        if resp.status_code != 429 and resp.status_code < 500:
            return resp
        if attempt < tries - 1:
            retry_after = str(resp.headers.get("Retry-After") or "")
            time.sleep(min(20, int(retry_after)) if retry_after.isdigit() else 2 * (attempt + 1))
    return resp


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _wiki_language(cfg: dict[str, Any] | None) -> str:
    cfg = cfg or {}
    tcfg = cfg.get("trends", {}) or {}
    explicit = str(tcfg.get("wiki_language") or "").strip()
    if explicit:
        return explicit.split("-")[0]
    language = str((cfg.get("account") or {}).get("language") or "tr-TR")
    return language.split("-")[0] or "tr"


def _search_wikipedia(topic: str, lang: str, limit: int, timeout: float = 10.0) -> list[str]:
    try:
        resp = _get(
            WIKI_API.format(lang=lang),
            params={
                "action": "query",
                "list": "search",
                "srsearch": topic,
                "srlimit": max(limit * 2, 6),
                "srnamespace": 0,
                "format": "json",
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        hits = (resp.json().get("query") or {}).get("search") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("Wikipedia araması başarısız: %s", exc)
        return []

    titles: list[str] = []
    for hit in hits:
        title = str(hit.get("title") or "").strip()
        if not title or title.lower().startswith(WIKI_SKIP_PREFIXES):
            continue
        titles.append(title)
    return titles[: max(limit + 3, limit)]


def _wiki_summary(title: str, lang: str, timeout: float = 10.0) -> dict[str, str] | None:
    try:
        resp = _get(
            WIKI_SUMMARY.format(lang=lang, title=urllib.parse.quote(title.replace(" ", "_"), safe="")),
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        kind = str(data.get("type") or "").lower()
        if "disambiguation" in kind:
            return None
        extract = _clean(str(data.get("extract") or ""))
        if len(extract) < 80:
            return None
        content_urls = data.get("content_urls") or {}
        url = str(((content_urls.get("desktop") or {}).get("page")) or "")
        if not url:
            url = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
        return {
            "title": str(data.get("title") or title),
            "url": url,
            "publisher": "Wikipedia",
            "extract": extract[:900],
        }
    except Exception as exc:  # noqa: BLE001
        log.debug("Wikipedia özeti alınamadı (%s): %s", title, exc)
        return None


_QUERY_STOPWORDS = {
    "neden", "nasıl", "nasil", "nedir", "ne", "mi", "mı", "mu", "mü", "midir", "mudur",
    "kim", "kimdir", "nerede", "nereye", "zaman", "zamanla", "gerçekten", "acaba",
    "olur", "olurdu", "oldu", "olacak", "olsaydı", "olsaydi", "olmasaydı", "olmasaydi",
    "var", "yok", "mıdır", "eğer", "eger", "peki", "daha", "en", "çok", "cok", "bir",
    "bu", "şu", "su", "o", "ve", "ile", "için", "icin", "gibi", "kadar", "hakkında",
    "hakkinda", "aslında", "aslinda", "biliyor", "musun", "misin", "müsün", "mısın",
}

_QUERY_STOPWORDS |= {
    "hep", "sık", "sik", "her", "hangi", "niçin", "nicin", "olan", "oluyor", "olmak", "oluşur",
    "etki", "etkiler", "etkiliyor", "eder", "ediyor", "yapar", "değiştiriyor", "hızlı", "hizli",
    "böyle", "boyle", "herkes", "bütün", "tüm", "sadece", "bile", "mıydı", "miydi", "the", "and", "why", "how",
}

# Sık görülen Türkçe ad çekim ekleri (sadeleştirilmiş harflerle), uzundan kısaya.
_SUFFIXES = sorted(
    {
        "larinin", "lerinin", "larinda", "lerinde", "larindan", "lerinden", "larini", "lerini",
        "larina", "lerine", "lari", "leri", "larin", "lerin", "larda", "lerde", "lardan", "lerden",
        "lara", "lere", "lar", "ler", "sinin", "sunun", "sinda", "sinde", "sindan", "sinden",
        "nin", "nun", "dan", "den", "tan", "ten", "da", "de", "ta", "te", "si", "su", "yi", "yu",
        "ya", "ye", "in", "un", "i", "u", "a", "e",
    },
    key=len,
    reverse=True,
)


def _fold(text: str) -> str:
    """Büyük/küçük harf ve aksan farkını kaldır (İ/I/ı -> i, ñ -> n, ş -> s)."""
    text = str(text or "").replace("İ", "i").replace("I", "i").replace("ı", "i").lower()
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _stem(word: str) -> str:
    """Kaba kök: en az 3 harf kalacak şekilde tek bir çekim eki at."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _stems(text: str) -> list[str]:
    stop = {_fold(w) for w in _QUERY_STOPWORDS}
    out: list[str] = []
    for word in re.findall(r"[^\W_]+", _fold(text)):
        if word in stop:
            continue
        stem = _stem(word)
        if stem not in out:
            out.append(stem)
    return out


def _same(a: str, b: str) -> bool:
    """İki kök aynı sözcük mü? Ünsüz yumuşaması ve kalan tek harflik ek farkına izin ver."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 4 and len(long_) - len(short) <= 1 and long_.startswith(short)


def _contains(haystack: list[str], needles: list[str]) -> bool:
    return bool(needles) and all(any(_same(n, h) for h in haystack) for n in needles)


def title_matches(title: str, query: str) -> bool:
    """Madde başlığı aramanın kendisi mi?

    Başlık ve arama aynı sözcüklerden oluşmalı; arama iki ve daha çok sözcükse
    daha uzun bir başlık da kabul edilir ("Van depremi" -> "2011 Van depremi").
    """
    title_stems = _stems(re.sub(r"\([^)]*\)", " ", title))
    query_stems = _stems(query)
    if not _contains(title_stems, query_stems):
        return False
    return len(query_stems) >= 2 or len(title_stems) == len(query_stems)


def mentions_topic(text: str, topic: str, needed: int = 2) -> bool:
    """Metin konunun en az `needed` anahtar sözcüğünü (o kadar yoksa hepsini) anıyor mu?"""
    keys = _stems(topic)
    body = set(_stems(text))
    hits = sum(1 for key in keys if any(_same(key, word) for word in body))
    return bool(keys) and hits >= min(needed, len(keys))


def _fallback_queries(topic: str) -> list[str]:
    """LLM araması yoksa: konudaki yan yana anahtar sözcük ikilileri, sonra tek sözcükler."""
    stop = {_fold(w) for w in _QUERY_STOPWORDS}
    words = [w for w in re.findall(r"[^\W_]+", topic or "") if len(w) >= 2]
    keep = [(i, w) for i, w in enumerate(words) if _fold(w) not in stop]
    pairs = [f"{a} {b}" for (i, a), (j, b) in zip(keep, keep[1:]) if j == i + 1]
    return pairs + [w for _, w in keep if len(w) >= 3]


def fetch_wikipedia_sources(
    topic: str,
    language: str = "tr-TR",
    limit: int = 4,
    timeout: float = 10.0,
    queries: list[str] | None = None,
    queries_en: list[str] | None = None,
) -> list[dict[str, str]]:
    """Konuyla gerçekten ilgili Wikipedia maddelerini (başlık, URL, özet) getir.

    `queries`: LLM'in önerdiği madde adları. Verilmezse konu cümlesinden türetilir;
    o durumda tek sözcüklük bir maddenin özeti konudan da söz etmelidir
    ("güvenli liman" sorusuna gemi limanı maddesi girmesin).
    """
    lang = (language or "tr").split("-")[0] or "tr"
    english = [q for q in (_clean(q) for q in queries_en or []) if q]
    # Kanal İngilizceyse ana aramalar da İngilizce madde adlarıdır.
    guided = english if lang == "en" else [q for q in (_clean(q) for q in queries or []) if q]
    plan = [(q, lang, bool(guided)) for q in (guided or _fallback_queries(topic))]
    if lang != "en":
        plan += [(q, "en", True) for q in english]

    results: list[dict[str, str]] = []
    seen: set[str] = set()

    def _relevant(item: dict[str, str], query: str, query_lang: str, trusted: bool) -> bool:
        text = f"{item['title']} {item['extract']}"
        if not trusted:
            return len(_stems(query)) >= 2 or mentions_topic(text, topic)
        # LLM önerisi de yanılabilir: madde konudan, İngilizce maddede öteki aramalardan söz etmeli.
        if query_lang != "en":
            return mentions_topic(text, topic, needed=1)
        others = " ".join([topic, *(q for q in english if q != query)])
        return len(english) < 2 or mentions_topic(text, others, needed=1)

    def _add(item: dict[str, str] | None, query: str, query_lang: str, trusted: bool) -> bool:
        if not item:
            return False
        if not _relevant(item, query, query_lang, trusted):
            log.info("İlgisiz madde atlandı: '%s' (arama: '%s')", item["title"], query)
            return False
        key = urllib.parse.unquote(item["url"]).rstrip("/").lower()
        if key not in seen:
            seen.add(key)
            results.append(item)
        return True

    for query, query_lang, trusted in plan[:12]:
        if len(results) >= limit:
            break
        # Önce tam madde adı: Wikipedia yönlendirmeleri de doğru maddeye götürür.
        if _add(_wiki_summary(query, query_lang, timeout=timeout), query, query_lang, trusted):
            continue
        for title in _search_wikipedia(query, query_lang, 4, timeout=timeout):
            if title_matches(title, query) and _add(
                _wiki_summary(title, query_lang, timeout=timeout), query, query_lang, trusted
            ):
                break
    log.info("Wikipedia: %d arama -> %d ilgili madde", len(plan), len(results))
    return results[:limit]


def verify_url(url: str, topic: str = "", timeout: float = 8.0) -> bool:
    """Adres gerçekten açılıyor ve (konu verildiyse) sayfa konudan söz ediyor mu?

    Wikipedia adresleri burada kabul edilmez: güvenilir maddeler araştırma adımında
    zaten toplanır, bunun dışındakiler LLM tahmindir.
    """
    url = str(url or "").strip()
    if not re.match(r"^https?://[^\s]+$", url, re.I) or "wikipedia.org/" in url.lower():
        return False
    try:
        with requests.get(
            url,
            headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"},
            timeout=timeout,
            stream=True,
            allow_redirects=True,
        ) as resp:
            if not 200 <= resp.status_code < 300:
                return False
            if not topic:
                return True
            if "html" not in str(resp.headers.get("Content-Type") or "").lower():
                return False
            raw = b""
            for chunk in resp.iter_content(32_768):
                raw += chunk
                if len(raw) >= 600_000:
                    break
        page = raw.decode("utf-8", errors="ignore")
        page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
        return mentions_topic(html.unescape(re.sub(r"<[^>]+>", " ", page)), topic)
    except Exception as exc:  # noqa: BLE001
        log.debug("Kaynak adresi doğrulanamadı (%s): %s", url[:80], exc)
        return False


def fetch_research(
    topic: str,
    cfg: dict[str, Any] | None = None,
    limit: int | None = None,
    queries: list[str] | None = None,
    queries_en: list[str] | None = None,
) -> list[dict[str, str]]:
    """Gerçekçi modda senaryodan önce toplanan doğrulanmış kaynaklar."""
    cfg = cfg or {}
    ccfg = cfg.get("content", {}) or {}
    try:
        max_sources = max(1, int(ccfg.get("max_sources", 5) or 5))
    except (TypeError, ValueError):
        max_sources = 5
    count = max(1, limit or max_sources)
    results = fetch_wikipedia_sources(
        topic, language=_wiki_language(cfg), limit=count, queries=queries, queries_en=queries_en
    )
    log.info("Araştırma: %d doğrulanmış Wikipedia kaynağı bulundu", len(results))
    return results