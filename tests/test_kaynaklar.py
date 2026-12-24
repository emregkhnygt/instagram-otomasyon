"""Kaynakça ilgililiği ve en az kaynak kuralı (ağ ve LLM kullanmaz)."""

from __future__ import annotations

import argparse
import urllib.parse

import pytest

from src import llm, main, sources

LONG = " Bu özet, maddenin kısa sayılıp elenmemesi için yeterince uzun tutulmuş örnek bir metindir."


class FakeResponse:
    def __init__(self, status=200, data=None, body="", content_type="text/html; charset=utf-8"):
        self.status_code, self._data, self._body = status, data, body
        self.headers = {"Content-Type": content_type}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def iter_content(self, _size):
        yield self._body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def fake_wikipedia(monkeypatch, articles, search):
    """articles: {ad: (gerçek başlık, özet)}; search: her aramanın döndürdüğü başlıklar."""

    def get(url, params=None, **_):
        if "w/api.php" in url:
            return FakeResponse(data={"query": {"search": [{"title": t} for t in search]}})
        name = urllib.parse.unquote(url.rsplit("/", 1)[1]).replace("_", " ")
        if name not in articles:
            return FakeResponse(404)
        title, extract = articles[name]
        page = "https://tr.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
        return FakeResponse(data={"title": title, "extract": extract + LONG, "content_urls": {"desktop": {"page": page}}})

    monkeypatch.setattr(sources.requests, "get", get)


@pytest.mark.parametrize(
    "title, query",
    [
        ("El Niño", "El Nino"),
        ("2011 Van depremleri", "Van depremi"),
        ("Deprem", "depremler"),
        ("Enflasyon", "enflasyon"),
        ("Altın (element)", "Altın"),
        ("İstanbul", "istanbul"),
    ],
)
def test_ilgili_baslik_kabul(title, query):
    assert sources.title_matches(title, query)


@pytest.mark.parametrize(
    "title, query",
    [
        ("Huaynaputina", "Van depremleri"),
        ("Gürcüler", "El Nino"),
        ("Rusya", "Altın"),
        ("2021-2022 Belarus-Avrupa Birliği sınır krizi", "küresel kriz"),
        ("Celâlî isyanları", "Enflasyon"),
        ("İsveç ekonomisi", "maaş artışı"),
        ("Altın Kelebek Ödülleri", "Altın"),
        ("Liman", "güvenli liman"),
    ],
)
def test_ilgisiz_baslik_red(title, query):
    assert not sources.title_matches(title, query)


def test_ilgisiz_arama_sonucu_kaynakcaya_girmez(monkeypatch):
    fake_wikipedia(
        monkeypatch,
        {"El Niño": ("El Niño", "El Niño, Pasifik'te yüzey suyunun ısınmasıdır."), "Gürcüler": ("Gürcüler", "Bir halk.")},
        ["Gürcüler", "El Niño"],
    )
    found = sources.fetch_wikipedia_sources("El Nino havayı nasıl değiştiriyor?", queries=["El Nino"])
    assert [f["title"] for f in found] == ["El Niño"]


def test_llm_yokken_konudan_uretilen_arama(monkeypatch):
    fake_wikipedia(
        monkeypatch,
        {
            "liman": ("Liman", "Gemilerin yanaştığı yerdir."),
            "Altın": ("Altın", "Altın, krizlerde fiyatı izlenen değerli bir metaldir."),
        },
        ["Rusya"],
    )
    found = sources.fetch_wikipedia_sources("Altın fiyatları neden küresel krizlerde hep en güvenli liman oluyor?")
    assert [f["title"] for f in found] == ["Altın"]


def test_llm_onerisi_de_konuyla_ilgili_olmali(monkeypatch):
    fake_wikipedia(
        monkeypatch,
        {"Rusya": ("Rusya", "Doğu Avrupa ve Kuzey Asya'da bir ülkedir."), "Fay": ("Fay", "Deprem üreten kırıktır.")},
        [],
    )
    found = sources.fetch_wikipedia_sources("Van depremleri neden sık oluyor?", queries=["Rusya", "Fay"])
    assert [f["title"] for f in found] == ["Fay"]


def test_ingilizce_kanal_ingilizce_aramalari_kullanir(monkeypatch):
    fake_wikipedia(monkeypatch, {"Gold": ("Gold", "A metal and safe haven asset."), "Altın": ("Altın", "Metal.")}, [])
    found = sources.fetch_wikipedia_sources(
        "Why is gold a safe haven?", language="en", queries=["Altın"], queries_en=["Gold", "Safe haven"]
    )
    assert [f["title"] for f in found] == ["Gold"]


def test_ingilizce_oneri_yoksa_turkce_madde_aranmaz(monkeypatch):
    fake_wikipedia(monkeypatch, {"Altın": ("Altın", "Gold metal."), "gold": ("Gold", "Gold is a haven asset.")}, [])
    found = sources.fetch_wikipedia_sources("Why is gold a haven?", language="en", queries=["Altın"])
    assert [f["title"] for f in found] == ["Gold"]


def test_yetersiz_kaynak_aciklamada_yazar():
    script = {"mode": "realistic", "title": "T", "description": "Metin.", "hashtags": ["#a"]}
    cfg = main.load_config()
    assert "Kaynak notu" not in main.upload.build_description(script, "reels", cfg)
    assert "Kaynak notu" in main.upload.build_description({**script, "sources_insufficient": True}, "reels", cfg)
    cfg["upload"]["show_sources"] = False
    assert "Kaynak notu" in main.upload.build_description({**script, "sources_insufficient": True}, "reels", cfg)


def test_yogunlukta_yeniden_dener(monkeypatch):
    replies = [FakeResponse(429), FakeResponse(200, data={})]
    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(sources.time, "sleep", lambda _s: None)
    assert sources._get("https://tr.wikipedia.org/x").status_code == 200


def test_dis_adres_konudan_soz_etmeli(monkeypatch):
    page = "<html><script>altın fiyat</script><body>{}</body></html>"
    topic = "Altın fiyatları krizde neden yükselir?"

    def serve(text, status=200):
        monkeypatch.setattr(sources.requests, "get", lambda *a, **k: FakeResponse(status, body=page.format(text)))

    serve("Alt&#305;n fiyatı yükseldi")
    assert sources.verify_url("https://ornek.org/a", topic)
    serve("Hoş geldiniz, ana sayfa")
    assert not sources.verify_url("https://ornek.org/a", topic)
    serve("Altın fiyatı", status=404)
    assert not sources.verify_url("https://ornek.org/a", topic)
    assert not sources.verify_url("https://tr.wikipedia.org/wiki/Uydurma", topic)


CFG = {"content": {"min_sources": 2, "max_sources": 5}, "trends": {}}
REAL = {"title": "Altın", "url": "https://tr.wikipedia.org/wiki/Alt%C4%B1n", "publisher": "Wikipedia", "extract": "Altın bir metaldir."}


def test_kaynakca_yalniz_arastirmadan(monkeypatch):
    monkeypatch.setattr(sources, "verify_url", lambda *a, **k: False)
    raw = [
        {"title": "Süslü ad", "url": "https://tr.wikipedia.org/wiki/Altın", "publisher": "X"},
        {"title": "Uydurma", "url": "https://tr.wikipedia.org/wiki/Uydurma", "publisher": "Wikipedia"},
    ]
    public, _ = llm._sanitize_sources_and_evidence(raw, [], [REAL], CFG, "reels", topic="Altın")
    assert [s["title"] for s in public] == ["Altın"]  # yüzde kodlu ve kodsuz adres aynı kaynaktır


def args(**kw):
    return argparse.Namespace(**{"topic": None, "type": "reels", **kw})


def test_kaynagi_olmayan_konu_degistirilir(monkeypatch):
    def pick(_a, st, *_):
        return ("kötü" if "kötü" not in st["used_topics"] else "iyi"), "trend", {}

    monkeypatch.setattr(main, "_pick_topic", pick)
    monkeypatch.setattr(main, "_research", lambda t, _c: [REAL, REAL] if t == "iyi" else [])
    state = {"used_topics": []}
    topic, _, _, research = main._pick_sourced_topic(args(), state, CFG, "reels")
    assert topic == "iyi" and len(research) == 2
    assert state["used_topics"] == []  # deneme gerçek geçmişi kirletmez


def test_elle_verilen_konu_degistirilmez(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "_pick_topic", lambda *a: calls.append(1) or ("benim konum", "manual", {}))
    monkeypatch.setattr(main, "_research", lambda *_: [])
    assert main._pick_sourced_topic(args(), {}, CFG, "reels")[0] == "benim konum"
    assert len(calls) == 1


def run_args(**kw):
    base = dict(topic=None, type="reels", force=True, dry_run=False, content_type="realistic", series=None, directive=None)
    return argparse.Namespace(**{**base, **kw})


@pytest.mark.parametrize("zorunlu", [True, False])
def test_kaynak_zorunlulugu_ayari(monkeypatch, tmp_path, zorunlu):
    cfg = main.load_config()
    cfg["content"]["require_min_sources"] = zorunlu
    cfg["content"]["min_sources"] = 2
    monkeypatch.setattr(main, "load_config", lambda: cfg)
    monkeypatch.delenv("CONTENT_TYPE", raising=False)
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "test")
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "test")
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(main, "_pick_sourced_topic", lambda *_: ("Konu", "trend", {}, []))
    monkeypatch.setattr(main.llm, "generate_script", lambda *a, **k: {"title": "T", "scenes": [{"narration": "a"}], "sources": [REAL]})

    class SesAsamasi(Exception):
        pass

    def synthesize(*_a, **_k):
        raise SesAsamasi

    monkeypatch.setattr(main.tts, "synthesize", synthesize)
    with pytest.raises(main.YetersizKaynak if zorunlu else SesAsamasi):
        main.run(run_args())


def test_eksik_anahtar_uretimden_once_soylenir(monkeypatch):
    monkeypatch.delenv("INSTAGRAM_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "test")
    monkeypatch.setattr(main, "_pick_sourced_topic", lambda *_: pytest.fail("üretim başladı"))
    with pytest.raises(RuntimeError, match="INSTAGRAM_ACCESS_TOKEN"):
        main.run(run_args())
