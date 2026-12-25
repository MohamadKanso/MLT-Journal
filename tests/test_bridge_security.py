import http.client
import json
import threading
from http.server import HTTPServer
from types import SimpleNamespace

import pytest

import mt5_bridge

LOGIN = {"login": "123", "password": "hunter2-test", "server": "Demo-Server"}


class FakeTerminal:
    """Stands in for the Windows-only MetaTrader5 package."""

    def __init__(self):
        self.logins = []

    def initialize(self, **kwargs):
        self.logins.append(kwargs)
        return True

    def account_info(self):
        return SimpleNamespace(login=123, name="Test", company="Broker", server="Demo-Server")

    def last_error(self):
        return "none"

    def shutdown(self):
        pass


@pytest.fixture
def terminal(tmp_path, monkeypatch):
    fake = FakeTerminal()
    monkeypatch.setattr(mt5_bridge, "mt5", fake, raising=False)
    monkeypatch.setattr(mt5_bridge, "MT5_AVAILABLE", True)
    monkeypatch.setattr(mt5_bridge, "_connected", False)
    monkeypatch.setattr(mt5_bridge, "CREDS_FILE", str(tmp_path / "data" / ".mt5_creds.json"))
    yield fake
    getattr(mt5_bridge, "_session", {}).clear()


@pytest.fixture
def request_bridge(terminal):
    server = HTTPServer(("127.0.0.1", 0), mt5_bridge.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def send(method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        c.request(method, path, json.dumps(body) if body else None, headers or {})
        r = c.getresponse()
        r.body = r.read().decode()
        return r

    yield send
    server.shutdown()
    server.server_close()


def saved():
    with open(mt5_bridge.CREDS_FILE) as f:
        return f.read()


def test_password_is_never_written_to_disk(terminal):
    assert mt5_bridge.connect(**LOGIN)[0]
    assert LOGIN["password"] not in saved()
    assert json.loads(saved()) == {"login": "123", "server": "Demo-Server"}


def test_password_saved_by_an_older_version_is_removed(terminal, tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / ".mt5_creds.json").write_text(json.dumps(LOGIN))
    assert mt5_bridge.load_creds()["login"] == "123"
    assert LOGIN["password"] not in saved()


def test_reconnects_with_the_password_while_running(terminal):
    mt5_bridge.connect(**LOGIN)
    mt5_bridge._connected = False
    assert mt5_bridge.ensure_connected()
    assert terminal.logins[-1]["password"] == LOGIN["password"]


def test_after_a_restart_uses_the_login_saved_in_the_terminal(terminal):
    mt5_bridge.save_creds({"login": "123", "server": "Demo-Server"})
    assert mt5_bridge.connect()[0]
    assert terminal.logins == [{"login": 123, "server": "Demo-Server"}]


def test_a_new_account_never_gets_the_old_password(terminal):
    mt5_bridge.connect(**LOGIN)
    mt5_bridge.connect(login="999", server="Other")
    assert "password" not in terminal.logins[-1]


def test_disconnect_stays_disconnected(request_bridge, terminal):
    request_bridge("POST", "/connect", LOGIN)
    request_bridge("POST", "/disconnect")
    assert json.loads(request_bridge("GET", "/status").body)["connected"] is False


def test_websites_cannot_read_the_account(request_bridge):
    r = request_bridge("GET", "/account", headers={"Origin": "https://evil.example"})
    assert r.status == 403
    assert r.getheader("Access-Control-Allow-Origin") is None


def test_websites_cannot_connect_an_account(request_bridge, terminal):
    r = request_bridge("POST", "/connect", LOGIN, {"Origin": "https://evil.example"})
    assert r.status == 403
    assert terminal.logins == []


def test_unknown_host_names_are_refused(request_bridge):
    assert request_bridge("GET", "/status", headers={"Host": "evil.example"}).status == 403


def test_the_journal_app_can_still_read_the_bridge(request_bridge):
    r = request_bridge("GET", "/status")
    assert r.status == 200
    assert json.loads(r.body)["mode"]
