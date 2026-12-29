"""Instagram yükleme akışı: yerel sahte Graph API sunucusuna karşı (internet kullanmaz)."""

from __future__ import annotations

import json
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
import yaml

from src import main, upload

ROOT = Path(__file__).resolve().parent.parent
VIDEO = b"mp4" * 5000


@pytest.fixture
def sunucu(monkeypatch, tmp_path):
    kayit = {"istekler": [], "yukleme_ok": True, "durum": ["IN_PROGRESS", "FINISHED"], "resumable_hata": None, "yayin_kopar": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _yanit(self, kod, veri):
            govde = json.dumps(veri).encode()
            self.send_response(kod)
            self.send_header("Content-Length", str(len(govde)))
            self.end_headers()
            self.wfile.write(govde)

        def do_DELETE(self):
            kayit["istekler"].append(("taslak_sil", {}))
            self.send_response(204)
            self.end_headers()

        def do_GET(self):
            if self.path == "/gh/asset":
                self.send_response(302)
                self.send_header("Location", "https://imzali.example/video.mp4")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            kayit["istekler"].append(("durum", {}))
            sira = kayit["durum"]
            self._yanit(200, {"status_code": sira.pop(0) if len(sira) > 1 else sira[0]})

        def do_POST(self):
            govde = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.startswith("/rupload/"):
                kayit["istekler"].append(("yukle", {"yol": self.path, "govde": govde, "baslik": dict(self.headers)}))
                if kayit["yukleme_ok"]:
                    self._yanit(200, {"success": True})
                else:
                    self._yanit(400, {"debug_info": {"message": "red"}})
                return
            if self.path.startswith("/gh/dosya"):
                kayit["istekler"].append(("taslak_dosya", {"govde": govde}))
                self._yanit(201, {"url": taban + "/gh/asset"})
                return
            if self.path == "/gh/repos/ben/depo/releases":
                kayit["istekler"].append(("taslak", json.loads(govde)))
                self._yanit(201, {"url": taban + "/gh/release", "upload_url": taban + "/gh/dosya{?name,label}"})
                return
            form = {k: v[0] for k, v in parse_qs(govde.decode()).items()}
            ad = "yayinla" if self.path.endswith("/media_publish") else "container"
            kayit["istekler"].append((ad, form))
            if ad == "yayinla" and kayit["yayin_kopar"]:
                self.connection.close()
                return
            if "upload_type" in form and kayit["resumable_hata"]:
                self._yanit(400, {"error": {"code": kayit["resumable_hata"], "message": "red"}})
                return
            self._yanit(200, {"id": "MEDYA" if ad == "yayinla" else "KUTU"})

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    taban = f"http://127.0.0.1:{httpd.server_port}"
    monkeypatch.setattr(upload, "GRAPH_BASE", taban)
    monkeypatch.setattr(upload, "RUPLOAD_BASE", taban + "/rupload")
    monkeypatch.setattr(upload, "GITHUB_API", taban + "/gh")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("GITHUB_REPOSITORY", "ben/depo")
    monkeypatch.setenv("GITHUB_TOKEN", "GH")
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "TOKEN")
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "17890")
    monkeypatch.setenv("INSTAGRAM_POLL_SECONDS", "0")
    monkeypatch.delenv("INSTAGRAM_VIDEO_URL", raising=False)
    video = tmp_path / "final.mp4"
    video.write_bytes(VIDEO)
    kayit["video"] = video
    yield kayit
    httpd.shutdown()
    httpd.server_close()


def _gonder(kayit, kind="reels"):
    return upload.upload_video(kayit["video"], {"title": "T", "description": "Açıklama"}, kind, {}, "")


def _adlar(kayit):
    return [ad for ad, _ in kayit["istekler"]]


@pytest.mark.parametrize("kind", ["reels", "feed"])
def test_video_dogrudan_gonderilir(sunucu, kind):
    assert _gonder(sunucu, kind) == "MEDYA"
    assert _adlar(sunucu) == ["container", "yukle", "durum", "durum", "yayinla"]
    form = sunucu["istekler"][0][1]
    assert form["upload_type"] == "resumable" and form["media_type"] == "REELS"
    assert "video_url" not in form
    yukle = sunucu["istekler"][1][1]
    assert yukle["yol"] == "/rupload/KUTU" and yukle["govde"] == VIDEO
    assert yukle["baslik"]["file_size"] == str(len(VIDEO)) and yukle["baslik"]["offset"] == "0"
    assert yukle["baslik"]["Authorization"] == "OAuth TOKEN"


YEDEK = ["taslak", "taslak_dosya", "container", "durum", "durum", "taslak_sil", "yayinla"]


@pytest.mark.parametrize("asama", ["container", "dosya"])
def test_dogrudan_yukleme_kabul_edilmezse_gecici_adres(sunucu, asama):
    if asama == "container":
        sunucu["resumable_hata"] = 10
    else:
        sunucu["yukleme_ok"] = False
    assert _gonder(sunucu) == "MEDYA"
    assert _adlar(sunucu) == ["container"] + (["yukle"] if asama == "dosya" else []) + YEDEK
    istek = dict(sunucu["istekler"])
    assert istek["taslak"]["draft"] is True and istek["taslak_dosya"]["govde"] == VIDEO
    assert istek["container"]["video_url"] == "https://imzali.example/video.mp4"
    assert "upload_type" not in istek["container"]


def test_yedek_yolda_isleme_hatasi_taslagi_yine_siler(sunucu):
    sunucu["resumable_hata"] = 10
    sunucu["durum"] = ["ERROR"]
    assert _gonder(sunucu) == ""
    assert _adlar(sunucu)[-1] == "taslak_sil" and "yayinla" not in _adlar(sunucu)


def test_github_yoksa_yayinlanmaz(sunucu, monkeypatch):
    sunucu["resumable_hata"] = 10
    monkeypatch.delenv("GITHUB_TOKEN")
    assert _gonder(sunucu) == ""
    assert _adlar(sunucu) == ["container"]


def test_token_gecersizse_yedek_denenmez(sunucu):
    sunucu["resumable_hata"] = 190
    assert _gonder(sunucu) == ""
    assert _adlar(sunucu) == ["container"]


@pytest.mark.parametrize("son_durum, beklenen", [("PUBLISHED", "KUTU"), ("FINISHED", "")])
def test_yayin_cevabi_kaybolursa_durum_sorulur(sunucu, son_durum, beklenen):
    sunucu["yayin_kopar"] = True
    sunucu["durum"] = ["FINISHED", son_durum]
    assert _gonder(sunucu) == beklenen


def test_isleme_hatasinda_yayinlanmaz(sunucu):
    sunucu["durum"] = ["ERROR"]
    assert _gonder(sunucu) == ""
    assert "yayinla" not in _adlar(sunucu)


def test_sabit_adres_verilirse_dosya_gonderilmez(sunucu, monkeypatch):
    monkeypatch.setenv("INSTAGRAM_VIDEO_URL", "https://example.com/v.mp4")
    assert _gonder(sunucu) == "MEDYA"
    assert "yukle" not in _adlar(sunucu)
    assert "upload_type" not in sunucu["istekler"][0][1]


@pytest.mark.parametrize("wf", ["reels.yml", "feed.yml"])
@pytest.mark.parametrize(
    "olay, token, hesap, beklenen",
    [
        ("schedule", "false", "false", "false"),
        ("schedule", "true", "false", "false"),
        ("schedule", "true", "true", "true"),
        ("workflow_dispatch", "false", "false", "true"),
    ],
)
def test_zamanlanmis_calisma_secret_yoksa_atlanir(tmp_path, wf, olay, token, hesap, beklenen):
    data = yaml.safe_load((ROOT / ".github/workflows" / wf).read_text(encoding="utf-8"))
    ilk, *kalan = data["jobs"]["produce"]["steps"]
    assert ilk["id"] == "hazir"
    assert all("steps.hazir.outputs.uret == 'true'" in adim["if"] for adim in kalan)
    cikti = tmp_path / "out"
    subprocess.run(
        ["bash", "-e", "-c", ilk["run"]],
        env={"OLAY": olay, "TOKEN_VAR": token, "HESAP_VAR": hesap, "GITHUB_OUTPUT": str(cikti)},
        check=True,
    )
    assert re.fullmatch(f"uret={beklenen}\n", cikti.read_text())


@pytest.mark.parametrize("mode", ["realistic", "story"])
@pytest.mark.parametrize("media_id", ["", "MEDYA"])
def test_yayinlanamayan_konu_ve_bolum_harcanmaz(monkeypatch, tmp_path, mode, media_id):
    cfg = main.load_config()
    cfg["voice_fx"] = {"enabled": False}
    senaryo = {"title": "T", "scenes": [{"narration": "a"}], "sources": [{}, {}], "mode": mode}
    seri = {"id": "s", "premise": "p", "episodes": []}
    video = tmp_path / "final.mp4"
    video.write_bytes(VIDEO)
    kayit = []
    for ad in ("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_ACCOUNT_ID"):
        monkeypatch.setenv(ad, "test")
    monkeypatch.setattr(main, "load_config", lambda: cfg)
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(main, "_write_archive", lambda *_: main.ROOT / "state/archive/x.json")
    monkeypatch.setattr(main, "_pick_sourced_topic", lambda *_: ("Konu", "trend", {}, []))
    monkeypatch.setattr(main, "_prepare_story", lambda *_: ({}, seri, {}, "Konu", "story_new", "", ""))
    monkeypatch.setattr(main.llm, "generate_script", lambda *a, **k: senaryo)
    monkeypatch.setattr(main.tts, "synthesize", lambda *a, **k: [])
    monkeypatch.setattr(main.tts, "probe_duration", lambda *_: 1.0)
    monkeypatch.setattr(main.visuals, "fetch_scene_visual", lambda *_: {"kind": "image", "source": "x", "path": video})
    for ad in ("build_scene_clip", "concat_clips", "concat_audio", "mix_audio"):
        monkeypatch.setattr(main.assemble, ad, lambda *a, **k: video)
    monkeypatch.setattr(main.assemble, "finalize", lambda *a, **k: video)
    monkeypatch.setattr(main.subtitles, "build_ass", lambda *a, **k: None)
    monkeypatch.setattr(main.music, "build_music", lambda *a, **k: video)
    monkeypatch.setattr(main.thumbnail, "make_thumbnail", lambda *a, **k: video)
    monkeypatch.setattr(main.storage_mod, "backup_to_drive", lambda *a, **k: None)
    monkeypatch.setattr(main.upload, "upload_video", lambda *a, **k: media_id)
    monkeypatch.setattr(main.state_mod, "save_state", lambda st: kayit.append(("konu", st["used_topics"][-1])))
    monkeypatch.setattr(main.story_mod, "save_stories", lambda _: kayit.append(("bolum", len(seri["episodes"]))))
    kod = main.run(main._parse_args(["--type", "reels", "--content-type", mode]))
    if media_id:
        assert kod == 0
        assert kayit == ([("bolum", 1)] if mode == "story" else []) + [("konu", "Konu")]
    else:
        assert kod == 1 and kayit == [] and seri["episodes"] == []
