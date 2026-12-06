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
    # The default Whisper model dir is computed from %LOCALAPPDATA% at import.
    monkeypatch.setitem(cfg.DEFAULTS, "whisper_model_dir", str(root / "models"))
    # A fresh config follows the Windows display language; pin it so results
    # don't depend on the machine. test_config covers the detection itself.
    monkeypatch.setattr(cfg, "system_language", lambda: "en")

    # In-memory keyring: no test may read or write the real Windows
    # Credential Manager (the index page's has_api_key() used to read the
    # maintainer's real key, so what it rendered depended on the machine).
    # Tests that patch keyring.* themselves still layer on top of this.
    import keyring
    import keyring.errors
    store = {}

    def _delete(service, user):
        if (service, user) not in store:
            raise keyring.errors.PasswordDeleteError("not found")
        del store[(service, user)]

    monkeypatch.setattr(keyring, "get_password", lambda service, user: store.get((service, user)))
    monkeypatch.setattr(keyring, "set_password", lambda service, user, pw: store.__setitem__((service, user), pw))
    monkeypatch.setattr(keyring, "delete_password", _delete)


@pytest.fixture(autouse=True)
def _ffmpeg_available(monkeypatch):
    """RecordingService.start() refuses to record without ffmpeg (#88).
    Tests mock the Recorder and never run ffmpeg, so report it as present
    regardless of the machine; tests of the guard override this."""
    monkeypatch.setattr("app.recording_service.ffmpeg_available", lambda: True)
    import app.server  # noqa: F401  (loads the route modules in their real order)
    monkeypatch.setattr("app.routes.wizard.ffmpeg_available", lambda: True)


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
