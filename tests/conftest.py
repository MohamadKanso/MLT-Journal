import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def journal(tmp_path, monkeypatch):
    """The Flask app on a throwaway database and uploads folder."""
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: None)
    import app as module
    import database

    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "data" / "journal.db"))
    database.init_db()
    uploads = tmp_path / "static" / "uploads"
    uploads.mkdir(parents=True)
    monkeypatch.setitem(module.app.config, "UPLOAD_FOLDER", str(uploads))
    monkeypatch.setattr(module, "DEMO_MODE", False)
    return module


@pytest.fixture
def client(journal):
    return journal.app.test_client()
