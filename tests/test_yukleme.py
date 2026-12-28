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

from src import upload

ROOT = Path(__file__).resolve().parent.parent
VIDEO = b"mp4" * 5000


@pytest.fixture
def sunucu(monkeypatch, tmp_path):
    kayit = {"istekler": [], "yukleme_ok": True, "durum": ["IN_PROGRESS", "FINISHED"]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _yanit(self, kod, veri):
            govde = json.dumps(veri).encode()
            self.send_response(kod)
            self.send_header("Content-Length", str(len(govde)))
            self.end_headers()
            self.wfile.write(govde)

        def do_GET(self):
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
            form = {k: v[0] for k, v in parse_qs(govde.decode()).items()}
            ad = "yayinla" if self.path.endswith("/media_publish") else "container"
            kayit["istekler"].append((ad, form))
            self._yanit(200, {"id": "MEDYA" if ad == "yayinla" else "KUTU"})

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    taban = f"http://127.0.0.1:{httpd.server_port}"
    monkeypatch.setattr(upload, "GRAPH_BASE", taban)
    monkeypatch.setattr(upload, "RUPLOAD_BASE", taban + "/rupload")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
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


def test_yukleme_reddedilirse_yayinlanmaz(sunucu):
    sunucu["yukleme_ok"] = False
    assert _gonder(sunucu) == ""
    assert _adlar(sunucu) == ["container", "yukle"]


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
