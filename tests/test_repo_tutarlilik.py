"""Depo tutarlılığı: config ↔ panel ↔ workflow ↔ state (ağ ve LLM kullanmaz)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load_yaml(rel: str) -> dict:
    return yaml.safe_load((ROOT / rel).read_text(encoding="utf-8")) or {}


def _cfg_has(cfg: dict, path: str) -> bool:
    cur = cfg
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False
    return True


def _workflow(rel: str) -> dict:
    data = _load_yaml(rel)
    # PyYAML 1.1 `on:` anahtarını True olarak okur
    data["on"] = data.get("on", data.get(True)) or {}
    return data


def _panel_js() -> str:
    html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    start = html.index("<script>") + len("<script>")
    end = html.rindex("</script>")
    return html[start:end], html[:start]


def test_config_video_formatlari():
    cfg = _load_yaml("config.yaml")
    reels = cfg["video"]["reels"]
    feed = cfg["video"]["feed"]
    assert (reels["width"], reels["height"]) == (1080, 1920)
    assert (feed["width"], feed["height"]) == (1080, 1080)
    assert reels["target_seconds"] < feed["target_seconds"]
    assert "reels" not in cfg and "feed" not in cfg  # eski düz yapı kalmamış
    assert cfg["content"]["type"] in ("auto", "realistic", "fiction", "story")


def test_panel_config_alanlari_config_yaml_icinde_var():
    js, _ = _panel_js()
    cfg = _load_yaml("config.yaml")
    block = re.search(r"const CFG_FIELDS = \{(.*?)\};", js, re.S)
    assert block, "CFG_FIELDS bulunamadı"
    paths = re.findall(r"'([a-z][a-z0-9_]*\.[a-z0-9_.]+)'", block.group(1))
    assert len(paths) >= 18
    missing = sorted(p for p in set(paths) if not _cfg_has(cfg, p))
    assert missing == [], f"Panelin düzenlediği ama config.yaml'da olmayan alanlar: {missing}"


def test_panel_dom_idleri_ve_yasakli_kelimeler():
    js, head = _panel_js()
    ids_html = set(re.findall(r'id="([A-Za-z0-9_]+)"', head))
    ids_js = set(re.findall(r"\$\(['\"]#([A-Za-z0-9_]+)\)", js))
    assert ids_js - ids_html == set(), f"JS'in aradığı ama HTML'de olmayan id'ler: {sorted(ids_js - ids_html)}"
    for bad in ("__yt", "yt_otomasyon", "long.yml", "cfgShort", "cfgLong", "YouTube"):
        assert bad not in js, f"Panelde eski YouTube kalıntısı: {bad}"


def test_panel_uretim_girdileri_workflow_inputlariyla_uyumlu():
    js, _ = _panel_js()
    body = re.search(r"function buildInputs\(\)\s*\{(.*?)\n\}", js, re.S)
    assert body, "buildInputs bulunamadı"
    sent = set(re.findall(r"(?:^|\s)([a-z_]+):", body.group(1)))
    expected = {"kind", "topic", "content_type", "series", "directive", "dry_run"}
    assert expected <= sent, f"Panelin gönderdiği eksik girdiler: {sorted(expected - sent)}"
    for wf in ("reels.yml", "feed.yml"):
        data = _workflow(f".github/workflows/{wf}")
        inputs = set((data["on"]["workflow_dispatch"].get("inputs") or {}).keys())
        assert expected <= inputs, f"{wf} eksik girdiler: {sorted(expected - inputs)}"


@pytest.mark.parametrize(
    "rel, cron",
    [
        (".github/workflows/reels.yml", "0 6 * * *"),
        (".github/workflows/feed.yml", "0 11 * * 3,6"),
        (".github/workflows/trends.yml", "0 3,9,15,21 * * *"),
    ],
)
def test_workflow_cron_ifadeleri(rel, cron):
    data = _workflow(rel)
    crons = [entry.get("cron") for entry in data["on"].get("schedule") or []]
    assert cron in crons
    assert data.get("permissions", {}).get("contents") == "write"
    assert data.get("concurrency", {}).get("group") == "instagram-produce"


def test_workflowlar_state_ve_cikti_adimlarini_icerir():
    for wf in ("reels.yml", "feed.yml"):
        raw = (ROOT / ".github/workflows" / wf).read_text(encoding="utf-8")
        assert "git add -A state/" in raw
        assert "upload-artifact" in raw
        assert "python -m src.main --type " + wf.removesuffix(".yml") in raw
        assert "secrets.GDRIVE_FOLDER_ID" not in raw  # klasör ID'si değişken olmalı
        assert "vars.GDRIVE_FOLDER_ID" in raw
    tests_raw = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert "pytest" in tests_raw


def test_state_dosyalari_baslangic_yapisi():
    history = json.loads((ROOT / "state/history.json").read_text(encoding="utf-8"))
    assert isinstance(history.get("used_topics"), list) and isinstance(history.get("videos"), list)
    stories = json.loads((ROOT / "state/stories.json").read_text(encoding="utf-8"))
    assert isinstance(stories.get("stories"), list)
    trends = json.loads((ROOT / "state/trends.json").read_text(encoding="utf-8"))
    assert isinstance(trends.get("signals"), list) and "fetched_at" in trends


def test_gitignore_state_ve_yapilandirmayi_yok_saymaz():
    lines = [
        line.strip()
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "state/" not in lines
    assert not any(line.startswith("state/") and "archive" not in line for line in lines)
    assert "config.yaml" not in lines and "docs/index.html" not in lines
    assert ".env" in lines
