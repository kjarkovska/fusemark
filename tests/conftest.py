import pytest


@pytest.fixture(autouse=True)
def _isolate_user_data(tmp_path_factory, monkeypatch):
    r"""Point every test at a throwaway data dir, never the real
    %APPDATA%\FuseMark. A test that forgot the db_path / CONFIG_PATH
    fixtures once wrote a stray 'recording' job into the maintainer's real
    jobs.db; with this, such a test fails (uninitialised DB) instead."""
    import app.config as cfg
    import app.glossary as glossary
    import app.queue as q
    root = tmp_path_factory.mktemp("appdata")
    monkeypatch.setattr(cfg, "DATA_DIR", str(root))
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(root / "config.json"))
    monkeypatch.setattr(q, "DB_PATH", str(root / "jobs.db"))
    monkeypatch.setattr(glossary, "DATA_DIR", str(root))


@pytest.fixture(autouse=True)
def _ffmpeg_available(monkeypatch):
    """RecordingService.start() refuses to record without ffmpeg (#88).
    Tests mock the Recorder and never run ffmpeg, so report it as present
    regardless of the machine; tests of the guard override this."""
    monkeypatch.setattr("app.recording_service.ffmpeg_available", lambda: True)


@pytest.fixture
def tmp_vault(tmp_path):
    (tmp_path / "FuseMark" / "Templates").mkdir(parents=True)
    (tmp_path / "FuseMark" / "Meetings" / "Other").mkdir(parents=True)
    (tmp_path / "FuseMark" / "Transcripts").mkdir(parents=True)
    return tmp_path


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    import app.queue as q
    path = str(tmp_path / "jobs.db")
    monkeypatch.setattr(q, "DB_PATH", path)
    q.init_db()
    return path


@pytest.fixture
def flask_client(db_path, tmp_vault, monkeypatch, tmp_path):
    import app.config as cfg
    import app.server as srv
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "vault_path": str(tmp_vault), "setup_complete": True})
    srv.app.config["TESTING"] = True
    with srv.app.test_client() as c:
        yield c
