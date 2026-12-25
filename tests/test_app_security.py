import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def uploads(journal):
    return Path(journal.app.config["UPLOAD_FOLDER"])


# ── Demo mode ────────────────────────────────────────────────────────────────

def test_demo_mode_cannot_delete_images(journal, client, monkeypatch):
    monkeypatch.setattr(journal, "DEMO_MODE", True)
    image = uploads(journal) / "chart.png"
    image.write_bytes(b"x")
    assert client.post("/api/upload/delete", json={"filename": "chart.png"}).status_code == 403
    assert image.exists()


@pytest.mark.parametrize("path", ["/api/live/connect", "/api/live/disconnect"])
def test_demo_mode_cannot_control_the_mt5_connection(journal, client, monkeypatch, path):
    monkeypatch.setattr(journal, "DEMO_MODE", True)
    monkeypatch.setattr(journal, "mt5_post", lambda *a: {"success": True})
    assert client.post(path, json={}).status_code == 403


# ── Requests from other websites ─────────────────────────────────────────────

def test_other_websites_cannot_change_data(client):
    r = client.post("/api/trash/restore/1", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_the_app_itself_can_change_data(client):
    r = client.post("/api/trades", json={"pairs": "GBPUSD"}, headers={"Origin": "http://localhost"})
    assert r.status_code == 201


def test_unknown_host_names_are_refused(client):
    """Stops DNS rebinding: a website pointing its own domain at 127.0.0.1."""
    assert client.get("/api/trades", headers={"Host": "evil.example:5000"}).status_code == 403


def test_local_only_by_default(journal, monkeypatch):
    monkeypatch.delenv("MLT_HOST", raising=False)
    assert journal.bind_host() == "127.0.0.1"


# ── SQL and files ────────────────────────────────────────────────────────────

def test_filter_names_cannot_inject_sql(client):
    client.post("/api/trades", json={"pairs": "GBPUSD"})
    r = client.get("/api/trades", query_string={"1=1 OR pairs": "nothing"})
    assert r.status_code == 400


def test_known_filters_still_work(client):
    client.post("/api/trades", json={"pairs": "GBPUSD"})
    client.post("/api/trades", json={"pairs": "EURUSD"})
    r = client.get("/api/trades?pairs=GBPUSD")
    assert [t["pairs"] for t in r.get_json()] == ["GBPUSD"]


@pytest.mark.parametrize("method,path", [("post", "/api/trades"), ("put", "/api/trades/1")])
def test_field_names_cannot_inject_sql(client, method, path):
    client.post("/api/trades", json={"pairs": "GBPUSD"})
    r = getattr(client, method)(path, json={"pairs=(SELECT 1), notes": "x"})
    assert r.status_code == 400


@pytest.mark.parametrize("path", ["/api/trash/{}", "/api/trash/empty"])
def test_deleting_a_trade_cannot_delete_files_outside_uploads(journal, client, path):
    outside = uploads(journal).parent / "keep.txt"
    outside.write_text("keep")
    images = json.dumps(["../keep.txt"])
    tid = client.post("/api/trades", json={"chart_images": images}).get_json()["id"]
    client.delete(f"/api/trades/{tid}")
    assert client.delete(path.format(tid)).status_code == 200
    assert outside.exists()


def test_deleting_a_trade_deletes_its_images(journal, client):
    image = uploads(journal) / "chart.png"
    image.write_bytes(b"x")
    images = json.dumps([{"filename": "chart.png"}])
    tid = client.post("/api/trades", json={"chart_images": images}).get_json()["id"]
    client.delete(f"/api/trades/{tid}")
    client.delete(f"/api/trash/{tid}")
    assert not image.exists()


def test_deleting_an_image_without_a_name_is_harmless(client):
    assert client.post("/api/upload/delete", json={}).status_code == 200


# ── A fresh clone shows the app ──────────────────────────────────────────────

def test_every_script_and_style_the_page_loads_is_served(client):
    html = client.get("/").get_data(as_text=True)
    files = re.findall(r'(?:src|href)="(/[^"]+\.(?:js|css))"', html)
    assert files
    for f in files:
        assert client.get(f).mimetype in {"text/javascript", "application/javascript", "text/css"}, f


def test_mt5_package_is_only_required_on_windows():
    line = next(l for l in (ROOT / "requirements.txt").read_text().splitlines() if l.startswith("MetaTrader5"))
    assert 'sys_platform == "win32"' in line
