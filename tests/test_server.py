import io
import json
import threading
from unittest.mock import MagicMock, patch

import pytest

import app.queue as q


# ------------------------------------------------------------------
# Basic routes
# ------------------------------------------------------------------

def test_index_ok(flask_client):
    r = flask_client.get("/")
    assert r.status_code == 200


def test_status_not_recording(flask_client):
    r = flask_client.get("/status")
    data = r.get_json()
    assert data["recording"] is False
    assert data["job_id"] is None
    assert data["elapsed_seconds"] == 0


def test_status_reports_recording_started_elsewhere(flask_client, tmp_path, monkeypatch):
    """#80: a recording started from the tray must show up in /status, with
    its duration, so the open page can switch to the recording view."""
    import app.config as cfg
    import app.server as srv
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    with patch("app.recorder.Recorder", return_value=MagicMock()):
        srv._recording_service.start(label="From tray")
    try:
        data = flask_client.get("/status").get_json()
        assert data["recording"] is True
        assert data["job_id"]
        assert isinstance(data["elapsed_seconds"], int)
    finally:
        srv._recording_service.stop()


# ------------------------------------------------------------------
# /level — real capture signal for the level meter (#43)
# ------------------------------------------------------------------

def test_level_when_not_recording(flask_client):
    r = flask_client.get("/level")
    assert r.status_code == 200
    assert r.get_json() == {
        "recording": False,
        "system": 0.0,
        "mic": 0.0,
        "signal": False,
        "system_silent": False,
        "mic_silent": False,
    }


def test_level_while_recording_returns_rms(flask_client, monkeypatch):
    import app.server as srv
    mock_service = MagicMock()
    mock_service.recorder.levels.return_value = {
        "system": 0.42,
        "mic": 0.13,
        "system_bytes": 1000,
        "mic_bytes": 0,
        "system_silent": False,
        "mic_silent": True,
    }
    monkeypatch.setattr(srv, "_recording_service", mock_service)

    r = flask_client.get("/level")
    assert r.status_code == 200
    data = r.get_json()
    assert data["recording"] is True
    assert data["system"] == 0.42
    assert data["mic"] == 0.13
    assert data["signal"] is True  # system_bytes > 0
    assert data["system_silent"] is False
    assert data["mic_silent"] is True


def test_level_json_contract_keys(flask_client):
    r = flask_client.get("/level")
    assert set(r.get_json().keys()) == {
        "recording", "system", "mic", "signal", "system_silent", "mic_silent",
    }


def test_level_rejects_spoofed_host(flask_client):
    r = flask_client.get("/level", headers={"Host": "evil.com"})
    assert r.status_code == 403


def test_jobs_empty(flask_client):
    r = flask_client.get("/jobs")
    assert r.status_code == 200
    assert r.get_json() == []


def test_delete_jobs_empty_queue(flask_client):
    r = flask_client.delete("/jobs")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True


def test_templates_empty_dir(flask_client):
    r = flask_client.get("/api/templates")
    assert r.status_code == 200
    assert r.get_json() == []


def test_templates_lists_files(flask_client, tmp_vault):
    (tmp_vault / "FuseMark" / "Templates" / "Meeting.md").write_text("t", encoding="utf-8")
    (tmp_vault / "FuseMark" / "Templates" / "Standup.md").write_text("t", encoding="utf-8")
    r = flask_client.get("/api/templates")
    assert r.get_json() == ["Meeting", "Standup"]


# ------------------------------------------------------------------
# Host/Origin validation (DNS rebinding + CSRF guard)
# ------------------------------------------------------------------

def test_spoofed_host_rejected(flask_client):
    r = flask_client.get("/status", headers={"Host": "evil.com"})
    assert r.status_code == 403


def test_spoofed_host_rejected_on_post_route(flask_client):
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "hello"}),
        content_type="application/json",
        headers={"Host": "evil.com"},
    )
    assert r.status_code == 403


def test_cross_origin_request_rejected(flask_client):
    r = flask_client.post(
        "/start",
        json={},
        headers={"Origin": "https://evil.com"},
    )
    assert r.status_code == 403


def test_same_origin_request_allowed(flask_client):
    r = flask_client.get("/status", headers={"Origin": "http://127.0.0.1:5000"})
    assert r.status_code == 200


def test_default_test_client_requests_unaffected(flask_client):
    # No explicit Host/Origin override — mirrors every other test in this file.
    r = flask_client.get("/status")
    assert r.status_code == 200


# ------------------------------------------------------------------
# Import transcript
# ------------------------------------------------------------------

def test_import_empty_body(flask_client):
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({}),
        content_type="application/json",
    )
    assert r.status_code == 400
    assert "transcript required" in r.get_json()["error"]


def test_import_blank_transcript(flask_client):
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "   "}),
        content_type="application/json",
    )
    assert r.status_code == 400


def test_import_transcript_too_large(flask_client):
    import app.server as srv
    big = "a" * (srv.MAX_TRANSCRIPT_CHARS + 1)
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": big}),
        content_type="application/json",
    )
    assert r.status_code == 413


def test_oversized_upload_returns_clean_json_413(flask_client):
    import app.server as srv
    orig = srv.app.config["MAX_CONTENT_LENGTH"]
    srv.app.config["MAX_CONTENT_LENGTH"] = 10  # force the limit for this request
    try:
        r = flask_client.post(
            "/import-audio",
            data={"audio": (io.BytesIO(b"x" * 100), "test.mp3")},
            content_type="multipart/form-data",
        )
        assert r.status_code == 413
        assert "error" in r.get_json()  # JSON body, not Werkzeug's HTML page
        assert r.get_json()["error"] == "The file is too large (max 500 MB)."  # UI language: en
    finally:
        srv.app.config["MAX_CONTENT_LENGTH"] = orig


def test_import_creates_job(flask_client):
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "Ahoj světe.", "label": "Test Meeting"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    data = r.get_json()
    assert "job_id" in data
    job = q.get_job(data["job_id"])
    assert job["status"] == "queued"
    assert job["transcript"] == "Ahoj světe."
    assert job["label"] == "Test Meeting"


def test_import_stores_meeting_date(flask_client):
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "text", "meeting_date": "2025-01-15"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    job = q.get_job(r.get_json()["job_id"])
    assert job["meeting_date"] == "2025-01-15"


def test_import_stores_template(flask_client):
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "text", "template": "Meeting"}),
        content_type="application/json",
    )
    job = q.get_job(r.get_json()["job_id"])
    assert job["template"] == "Meeting"


def test_import_empty_template_stored_as_null(flask_client):
    r = flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "text", "template": ""}),
        content_type="application/json",
    )
    job = q.get_job(r.get_json()["job_id"])
    assert job["template"] is None


# ------------------------------------------------------------------
# Import audio
# ------------------------------------------------------------------

def test_import_audio_missing_file(flask_client):
    r = flask_client.post("/import-audio", data={})
    assert r.status_code == 400
    assert "audio file required" in r.get_json()["error"]


def test_import_audio_bad_extension(flask_client):
    data = {"audio": (io.BytesIO(b"data"), "recording.exe")}
    r = flask_client.post("/import-audio", data=data, content_type="multipart/form-data")
    assert r.status_code == 400
    assert "Unsupported file format" in r.get_json()["error"]


def test_import_audio_bad_extension_in_czech(flask_client):
    import app.config as cfg
    cfg.save({**cfg.DEFAULTS, "ui_language": "cs"})
    data = {"audio": (io.BytesIO(b"data"), "recording.exe")}
    r = flask_client.post("/import-audio", data=data, content_type="multipart/form-data")
    assert r.status_code == 400
    assert "Nepodporovaný formát" in r.get_json()["error"]


def test_import_audio_success(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    audio_bytes = io.BytesIO(b"\xff\xfb\x90\x00" * 100)
    data = {
        "audio": (audio_bytes, "meeting.mp3"),
        "label": "Standup",
        "scratch_notes": "Discussed roadmap",
    }
    r = flask_client.post("/import-audio", data=data, content_type="multipart/form-data")
    assert r.status_code == 200
    job_id = r.get_json()["job_id"]
    job = q.get_job(job_id)
    assert job["status"] == "queued"
    assert job["audio_path"].endswith(".mp3")
    assert job["scratch_notes"] == "Discussed roadmap"
    assert job["label"] == "Standup"


def test_import_audio_no_scratch_notes(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    data = {"audio": (io.BytesIO(b"\x00" * 16), "clip.wav")}
    r = flask_client.post("/import-audio", data=data, content_type="multipart/form-data")
    assert r.status_code == 200
    job = q.get_job(r.get_json()["job_id"])
    assert not job["scratch_notes"]


# ------------------------------------------------------------------
# Settings
# ------------------------------------------------------------------

def test_settings_save_ok(flask_client):
    r = flask_client.post(
        "/settings/save",
        data=json.dumps({"whisper_model": "small", "log_level": "INFO"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True


def test_settings_save_default_template(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    flask_client.post(
        "/settings/save",
        data=json.dumps({"default_template": "Meeting"}),
        content_type="application/json",
    )
    loaded = cfg.load()
    assert loaded["default_template"] == "Meeting"


# ------------------------------------------------------------------
# Job management
# ------------------------------------------------------------------

def test_delete_single_job(flask_client):
    job_id = q.create_job(label="finished")
    q.set_status(job_id, "queued")
    q.set_status(job_id, "done")
    r = flask_client.delete(f"/jobs/{job_id}")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    assert q.get_job(job_id) is None


def test_update_job_context(flask_client):
    job_id = q.create_job()
    r = flask_client.post(
        f"/jobs/{job_id}/context",
        data=json.dumps({"context": "extra info"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert q.get_job(job_id)["extra_context"] == "extra info"


def test_job_audio_keep_false_no_file(flask_client):
    job_id = q.create_job()
    q.set_status(job_id, "done")
    r = flask_client.post(
        f"/jobs/{job_id}/audio",
        data=json.dumps({"keep": False}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True


def test_job_audio_unknown_job_returns_404(flask_client):
    r = flask_client.post(
        "/jobs/nonexistent-id/audio",
        data=json.dumps({"keep": False}),
        content_type="application/json",
    )
    assert r.status_code == 404


def test_job_audio_keep_false_rejected_for_in_progress_job(flask_client, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"audio data")
    job_id = q.create_job()
    q.update_job(job_id, audio_path=str(audio))
    q.set_status(job_id, "transcribing")
    r = flask_client.post(
        f"/jobs/{job_id}/audio",
        data=json.dumps({"keep": False}),
        content_type="application/json",
    )
    assert r.status_code == 400
    assert audio.exists()


def test_job_audio_keep_true_allowed_for_in_progress_job(flask_client):
    job_id = q.create_job()
    q.set_status(job_id, "transcribing")
    r = flask_client.post(
        f"/jobs/{job_id}/audio",
        data=json.dumps({"keep": True}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert q.get_job(job_id)["keep_audio"] == 1


def test_languages_returns_list(flask_client):
    r = flask_client.get("/api/languages")
    assert r.status_code == 200
    langs = r.get_json()
    assert isinstance(langs, list)
    codes = {l["code"] for l in langs}
    assert "cs" in codes
    assert "en" in codes
    assert "auto" in codes


def test_languages_entries_have_code_and_name(flask_client):
    langs = flask_client.get("/api/languages").get_json()
    for entry in langs:
        assert "code" in entry and "name" in entry


def test_settings_save_llm_provider(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    flask_client.post(
        "/settings/save",
        data=json.dumps({"llm_provider": "openai"}),
        content_type="application/json",
    )
    assert cfg.load()["llm_provider"] == "openai"


def test_settings_save_language_updates_name(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    flask_client.post(
        "/settings/save",
        data=json.dumps({"language": "en"}),
        content_type="application/json",
    )
    loaded = cfg.load()
    assert loaded["language"] == "en"
    assert loaded["language_name"] == "English"


def test_settings_save_auto_detect_language(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    flask_client.post(
        "/settings/save",
        data=json.dumps({"language": "auto"}),
        content_type="application/json",
    )
    loaded = cfg.load()
    assert loaded["language"] == "auto"
    assert loaded["language_name"] == "Auto-detect"


def test_api_key_unknown_provider_returns_400(flask_client):
    r = flask_client.post(
        "/api-key",
        data=json.dumps({"key": "sk-test", "provider": "grok"}),
        content_type="application/json",
    )
    assert r.status_code == 400
    assert "Unknown provider" in r.get_json()["error"]


def test_api_key_no_key_returns_400(flask_client):
    r = flask_client.post(
        "/api-key",
        data=json.dumps({"key": "", "provider": "anthropic"}),
        content_type="application/json",
    )
    assert r.status_code == 400


def test_api_key_anthropic_saved(flask_client):
    from unittest.mock import patch
    with patch("app.llm.anthropic_provider.keyring.set_password") as mock_set:
        r = flask_client.post(
            "/api-key",
            data=json.dumps({"key": "sk-ant-test", "provider": "anthropic"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    mock_set.assert_called_once_with("FuseMark-Anthropic", "api_key", "sk-ant-test")


def test_api_key_openai_saved(flask_client):
    from unittest.mock import patch
    with patch("app.llm.openai_provider.keyring.set_password") as mock_set:
        r = flask_client.post(
            "/api-key",
            data=json.dumps({"key": "sk-openai-test", "provider": "openai"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    mock_set.assert_called_once_with("FuseMark-OpenAI", "api_key", "sk-openai-test")


def test_api_key_mistral_saved(flask_client):
    from unittest.mock import patch
    with patch("app.llm.mistral_provider.keyring.set_password") as mock_set:
        r = flask_client.post(
            "/api-key",
            data=json.dumps({"key": "ms-test", "provider": "mistral"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    mock_set.assert_called_once_with("FuseMark-Mistral", "api_key", "ms-test")


def test_jobs_list_after_import(flask_client):
    flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "one"}),
        content_type="application/json",
    )
    flask_client.post(
        "/import-transcript",
        data=json.dumps({"transcript": "two"}),
        content_type="application/json",
    )
    jobs = flask_client.get("/jobs").get_json()
    assert len(jobs) == 2


# ------------------------------------------------------------------
# audio_exists field in /jobs
# ------------------------------------------------------------------

def test_jobs_audio_exists_true_when_no_audio(flask_client):
    job_id = q.create_job()
    jobs = flask_client.get("/jobs").get_json()
    job = next(j for j in jobs if j["id"] == job_id)
    assert job["audio_exists"] is True


def test_jobs_audio_exists_true_when_file_present(flask_client, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"")
    job_id = q.create_job()
    q.update_job(job_id, audio_path=str(audio))
    jobs = flask_client.get("/jobs").get_json()
    job = next(j for j in jobs if j["id"] == job_id)
    assert job["audio_exists"] is True


def test_jobs_audio_exists_false_when_file_missing(flask_client, tmp_path):
    job_id = q.create_job()
    q.update_job(job_id, audio_path=str(tmp_path / "gone.mp3"))
    jobs = flask_client.get("/jobs").get_json()
    job = next(j for j in jobs if j["id"] == job_id)
    assert job["audio_exists"] is False


# ------------------------------------------------------------------
# POST /jobs/<id>/retry
# ------------------------------------------------------------------

def test_retry_unknown_job_returns_404(flask_client):
    r = flask_client.post("/jobs/nonexistent-id/retry")
    assert r.status_code == 404


def test_retry_non_error_job_returns_400(flask_client):
    job_id = q.create_job()
    q.set_status(job_id, "queued")
    r = flask_client.post(f"/jobs/{job_id}/retry")
    assert r.status_code == 400


def test_retry_missing_audio_returns_409(flask_client, tmp_path):
    job_id = q.create_job()
    q.update_job(job_id, status="error", error_message="oops",
                 audio_path=str(tmp_path / "gone.mp3"))
    r = flask_client.post(f"/jobs/{job_id}/retry")
    assert r.status_code == 409
    assert "deleted" in r.get_json()["error"].lower()


def test_retry_success_requeues_job(flask_client, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"")
    job_id = q.create_job()
    q.update_job(job_id, status="error", error_message="bad key",
                 audio_path=str(audio))
    r = flask_client.post(f"/jobs/{job_id}/retry")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    refreshed = q.get_job(job_id)
    assert refreshed["status"] == "queued"
    assert refreshed["error_message"] is None


def test_retry_import_job_no_audio_succeeds(flask_client):
    job_id = q.create_job()
    q.update_job(job_id, status="error", error_message="api error")
    r = flask_client.post(f"/jobs/{job_id}/retry")
    assert r.status_code == 200
    assert q.get_job(job_id)["status"] == "queued"


def _write_partial(path):
    import os
    import wave
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x01" * 50)


def test_retry_remixes_kept_partials_when_mix_had_failed(flask_client, tmp_path, monkeypatch):
    """#88: Retry on a recording whose mp3 mix failed re-mixes the kept raw
    audio, then queues the job."""
    import app.config as cfg
    from app.recorder import partial_paths
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    job_id = q.create_job(label="mix failed")
    q.update_job(job_id, status="error", error_message="could not be converted")
    for p in partial_paths(job_id):
        _write_partial(p)

    with patch("app.recorder.subprocess.run", return_value=MagicMock(returncode=0, stderr="")):
        r = flask_client.post(f"/jobs/{job_id}/retry")

    assert r.status_code == 200
    job = q.get_job(job_id)
    assert job["status"] == "queued"
    assert job["audio_path"].endswith(f"{job_id}.mp3")


def test_retry_remix_failure_returns_409_and_keeps_partials(flask_client, tmp_path, monkeypatch):
    import os
    import app.config as cfg
    from app.recorder import partial_paths
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    job_id = q.create_job(label="mix failed")
    q.update_job(job_id, status="error", error_message="could not be converted")
    paths = partial_paths(job_id)
    for p in paths:
        _write_partial(p)

    with patch("app.recorder.subprocess.run", side_effect=FileNotFoundError("ffmpeg")):
        r = flask_client.post(f"/jobs/{job_id}/retry")

    assert r.status_code == 409
    assert "ffmpeg" in r.get_json()["error"]
    assert q.get_job(job_id)["status"] == "error"
    assert all(os.path.exists(p) for p in paths)


def test_retry_resets_retry_count(flask_client, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"")
    job_id = q.create_job()
    q.update_job(job_id, status="error", error_message="bad key",
                 audio_path=str(audio), retry_count=5)
    r = flask_client.post(f"/jobs/{job_id}/retry")
    assert r.status_code == 200
    refreshed = q.get_job(job_id)
    assert refreshed["retry_count"] == 0


# ------------------------------------------------------------------
# Vault warning on index page
# ------------------------------------------------------------------

def test_index_shows_vault_warning_when_setup_complete_no_vault(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True, "vault_path": ""})
    r = flask_client.get("/")
    assert b"Output folder not configured" in r.data


def test_index_no_vault_warning_when_vault_set(flask_client, tmp_path, monkeypatch, tmp_vault):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True, "vault_path": str(tmp_vault)})
    r = flask_client.get("/")
    assert b'class="warning-banner"' not in r.data


# ------------------------------------------------------------------
# POST /start — recording control
# ------------------------------------------------------------------

def test_start_route_creates_job(flask_client, monkeypatch):
    import app.server as srv
    mock_svc = MagicMock()
    mock_svc.start.return_value = {"job_id": "abc-123"}
    monkeypatch.setattr(srv, "_recording_service", mock_svc)
    r = flask_client.post(
        "/start",
        data=json.dumps({"label": "Stand-up", "folder": "Other"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    # No per-meeting choice sent → the Settings default (notes on) applies (#82).
    mock_svc.start.assert_called_once_with(label="Stand-up", folder="Other", template="",
                                           generate_notes=True, meeting_language=None)


def test_start_route_already_recording_returns_400(flask_client, monkeypatch):
    import app.server as srv
    mock_svc = MagicMock()
    mock_svc.start.return_value = {"error": "Already recording"}
    monkeypatch.setattr(srv, "_recording_service", mock_svc)
    r = flask_client.post("/start", data=json.dumps({}), content_type="application/json")
    assert r.status_code == 400


def test_start_route_saves_template(flask_client, monkeypatch):
    import app.server as srv
    mock_svc = MagicMock()
    mock_svc.start.return_value = {"job_id": "abc-456"}
    monkeypatch.setattr(srv, "_recording_service", mock_svc)
    flask_client.post(
        "/start",
        data=json.dumps({"label": "x", "template": "Meeting"}),
        content_type="application/json",
    )
    mock_svc.start.assert_called_once_with(label="x", folder="Other", template="Meeting",
                                           generate_notes=True, meeting_language=None)


# ------------------------------------------------------------------
# POST /stop — recording control
# ------------------------------------------------------------------

def test_stop_route_not_recording_returns_400(flask_client, monkeypatch):
    import app.server as srv
    mock_svc = MagicMock()
    mock_svc.stop.return_value = {"error": "Not recording"}
    monkeypatch.setattr(srv, "_recording_service", mock_svc)
    r = flask_client.post("/stop", data=json.dumps({}), content_type="application/json")
    assert r.status_code == 400


def test_stop_route_success(flask_client, monkeypatch, tmp_path):
    import app.server as srv
    job_id = q.create_job(label="Stop test")
    mock_svc = MagicMock()
    mock_svc.stop.return_value = {"job_id": job_id, "audio_path": str(tmp_path / "rec.mp3")}
    mock_svc.current_job_id = job_id
    monkeypatch.setattr(srv, "_recording_service", mock_svc)
    r = flask_client.post("/stop", data=json.dumps({}), content_type="application/json")
    assert r.status_code == 200
    assert r.get_json()["job_id"] == job_id


# ------------------------------------------------------------------
# GET /settings
# ------------------------------------------------------------------

def test_settings_route_ok(flask_client, monkeypatch):
    import app.server as srv
    monkeypatch.setattr(srv, "_get_devices", lambda: [])
    r = flask_client.get("/settings")
    assert r.status_code == 200


# ------------------------------------------------------------------
# Autostart routes
# ------------------------------------------------------------------

def test_autostart_get_returns_enabled_state(flask_client):
    with patch("app.autostart.is_enabled", return_value=True):
        r = flask_client.get("/autostart")
    assert r.status_code == 200
    assert r.get_json()["enabled"] is True


def test_autostart_post_enable(flask_client):
    with patch("app.autostart.enable") as mock_en, \
         patch("app.autostart.disable") as mock_dis:
        r = flask_client.post(
            "/autostart",
            data=json.dumps({"enabled": True}),
            content_type="application/json",
        )
    assert r.status_code == 200
    mock_en.assert_called_once()
    mock_dis.assert_not_called()


def test_autostart_post_disable(flask_client):
    with patch("app.autostart.enable") as mock_en, \
         patch("app.autostart.disable") as mock_dis:
        r = flask_client.post(
            "/autostart",
            data=json.dumps({"enabled": False}),
            content_type="application/json",
        )
    assert r.status_code == 200
    mock_dis.assert_called_once()
    mock_en.assert_not_called()


# ------------------------------------------------------------------
# Open-glossary and open-log routes
# ------------------------------------------------------------------

def test_open_glossary_route(flask_client):
    with patch("app.glossary.open_glossary") as mock_open:
        r = flask_client.post("/open-glossary")
    assert r.status_code == 200
    mock_open.assert_called_once()


def test_open_log_not_found_returns_404(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    r = flask_client.post("/open-log")
    assert r.status_code == 404


def test_open_log_found_calls_startfile(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "fusemark.log").write_text("log content")
    with patch("app.server.os.startfile") as mock_sf:
        r = flask_client.post("/open-log")
    assert r.status_code == 200
    mock_sf.assert_called_once()


# ------------------------------------------------------------------
# keep_audio=False deletes existing audio file
# ------------------------------------------------------------------

def test_job_audio_keep_false_deletes_existing_file(flask_client, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"audio data")
    job_id = q.create_job()
    q.update_job(job_id, audio_path=str(audio))
    q.set_status(job_id, "done")
    r = flask_client.post(
        f"/jobs/{job_id}/audio",
        data=json.dumps({"keep": False}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert not audio.exists()


# ------------------------------------------------------------------
# /jobs/<id>/glossary — approve/dismiss glossary-term suggestions (#44)
# ------------------------------------------------------------------

def _job_with_suggestions(vault_path=None):
    job_id = q.create_job(label="glossary job")
    q.update_job(job_id, glossary_terms=json.dumps([
        {"canonical": "Jira", "aliases": ["Yira"], "context": "tracker", "type": "product"},
        {"canonical": "Kanban", "aliases": [], "context": "board", "type": "concept"},
    ]))
    q.set_status(job_id, "done")
    return job_id


def test_job_glossary_unknown_job_404(flask_client):
    r = flask_client.post(
        "/jobs/no-such-job/glossary",
        data=json.dumps({"approve": ["Jira"]}),
        content_type="application/json",
    )
    assert r.status_code == 404


def test_job_glossary_approve_calls_add_terms_with_full_dicts(flask_client):
    job_id = _job_with_suggestions()
    with patch("app.glossary.add_terms") as mock_add:
        mock_add.return_value = ["Jira"]
        r = flask_client.post(
            f"/jobs/{job_id}/glossary",
            data=json.dumps({"approve": ["Jira"]}),
            content_type="application/json",
        )
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["added"] == ["Jira"]
    mock_add.assert_called_once()
    (approved_dicts,), _ = mock_add.call_args
    assert approved_dicts == [{"canonical": "Jira", "aliases": ["Yira"], "context": "tracker", "type": "product"}]


@pytest.mark.parametrize("exc,status", [
    ("format", 409),
    (OSError("locked"), 500),
])
def test_job_glossary_write_failure_keeps_suggestions(flask_client, exc, status):
    """#89: if Glossary.md can't be written, the suggestions stay on the job
    so the user can fix the cause and approve again."""
    from app import queue as q
    from app.glossary import GlossaryFormatError
    if exc == "format":
        exc = GlossaryFormatError("Glossary.md's table must start with the columns ...")
    job_id = _job_with_suggestions()
    with patch("app.glossary.add_terms", side_effect=exc):
        r = flask_client.post(
            f"/jobs/{job_id}/glossary",
            data=json.dumps({"approve": ["Jira"]}),
            content_type="application/json",
        )
    assert r.status_code == status
    assert r.get_json()["ok"] is False
    assert r.get_json()["error"]
    assert q.get_job(job_id)["glossary_terms"]


def test_job_glossary_approve_is_case_insensitive(flask_client):
    job_id = _job_with_suggestions()
    with patch("app.glossary.add_terms", return_value=["Jira"]) as mock_add:
        r = flask_client.post(
            f"/jobs/{job_id}/glossary",
            data=json.dumps({"approve": ["jira"]}),
            content_type="application/json",
        )
    assert r.status_code == 200
    mock_add.assert_called_once()


def test_job_glossary_dismiss_does_not_call_add_terms(flask_client):
    job_id = _job_with_suggestions()
    with patch("app.glossary.add_terms") as mock_add:
        r = flask_client.post(
            f"/jobs/{job_id}/glossary",
            data=json.dumps({"approve": []}),
            content_type="application/json",
        )
    assert r.status_code == 200
    assert r.get_json()["added"] == []
    mock_add.assert_not_called()


def test_job_glossary_empty_body_is_dismiss(flask_client):
    job_id = _job_with_suggestions()
    with patch("app.glossary.add_terms") as mock_add:
        r = flask_client.post(f"/jobs/{job_id}/glossary")
    assert r.status_code == 200
    mock_add.assert_not_called()


def test_job_glossary_clears_column_on_approve(flask_client):
    job_id = _job_with_suggestions()
    with patch("app.glossary.add_terms", return_value=["Jira"]):
        flask_client.post(
            f"/jobs/{job_id}/glossary",
            data=json.dumps({"approve": ["Jira"]}),
            content_type="application/json",
        )
    assert q.get_job(job_id)["glossary_terms"] is None


def test_job_glossary_clears_column_on_dismiss(flask_client):
    job_id = _job_with_suggestions()
    flask_client.post(
        f"/jobs/{job_id}/glossary",
        data=json.dumps({"approve": []}),
        content_type="application/json",
    )
    assert q.get_job(job_id)["glossary_terms"] is None


def test_job_glossary_ignores_canonicals_not_in_suggestions(flask_client):
    job_id = _job_with_suggestions()
    with patch("app.glossary.add_terms") as mock_add:
        r = flask_client.post(
            f"/jobs/{job_id}/glossary",
            data=json.dumps({"approve": ["NotSuggested"]}),
            content_type="application/json",
        )
    assert r.status_code == 200
    mock_add.assert_not_called()


def test_job_glossary_survives_corrupt_glossary_terms_json(flask_client):
    job_id = q.create_job(label="corrupt")
    q.update_job(job_id, glossary_terms="not valid json")
    q.set_status(job_id, "done")
    r = flask_client.post(
        f"/jobs/{job_id}/glossary",
        data=json.dumps({"approve": ["Jira"]}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.get_json()["added"] == []


def test_job_glossary_approve_round_trips_to_whisper_prompt(flask_client, tmp_vault):
    """Every other test in this section mocks app.glossary.add_terms to
    isolate the route. This one doesn't — it's the actual end-to-end chain
    #35 asked for: approve via the real route -> real add_terms() -> real
    Glossary.md on disk -> build_whisper_prompt() picks up the new term.
    Also re-proves the pipe-escaping fix survives through the route, not
    just through direct glossary.py calls (context contains a literal '|')."""
    import app.glossary as gl

    job_id = q.create_job(label="glossary round trip")
    q.update_job(job_id, glossary_terms=json.dumps([
        {"canonical": "Kanban", "aliases": ["Kánban"], "context": "board | backlog", "type": "concept"},
        {"canonical": "Unapproved", "aliases": [], "context": "", "type": ""},
    ]))
    q.set_status(job_id, "done")

    r = flask_client.post(
        f"/jobs/{job_id}/glossary",
        data=json.dumps({"approve": ["Kanban"]}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.get_json()["added"] == ["Kanban"]

    glossary_path = tmp_vault / "FuseMark" / "Glossary.md"
    assert glossary_path.exists()

    reloaded = gl.load()["terms"]
    assert len(reloaded) == 1
    assert reloaded[0]["canonical"] == "Kanban"
    assert reloaded[0]["context"] == "board | backlog"  # pipe survived escape/unescape

    prompt = gl.build_whisper_prompt()
    assert "Kanban" in prompt
    assert "Kánban" in prompt
    assert "Unapproved" not in prompt


# ------------------------------------------------------------------
# /api/model-status
# ------------------------------------------------------------------

def test_model_status_not_downloaded(flask_client, monkeypatch):
    import app.server as srv
    monkeypatch.setattr(srv, "_dl", {})
    with patch("app.transcription.local._model_is_downloaded", return_value=False):
        r = flask_client.get("/api/model-status")
    assert r.status_code == 200
    data = r.get_json()
    assert "large-v3-turbo" in data
    entry = data["large-v3-turbo"]
    assert entry["downloaded"] is False
    assert entry["downloading"] is False
    assert entry["error"] is None
    assert "disk_mb" in entry


def test_model_status_downloaded(flask_client, monkeypatch):
    import app.server as srv
    monkeypatch.setattr(srv, "_dl", {})
    with patch("app.transcription.local._model_is_downloaded", return_value=True):
        r = flask_client.get("/api/model-status")
    data = r.get_json()
    assert data["large-v3-turbo"]["downloaded"] is True
    assert data["large-v3-turbo"]["downloading"] is False


def test_model_status_downloading_shows_mb(flask_client, monkeypatch):
    import app.server as srv
    monkeypatch.setattr(srv, "_dl", {
        "large-v3-turbo": {"downloading": True, "downloaded_mb": 0, "error": None},
    })
    monkeypatch.setattr(srv, "_dir_size_mb", lambda path: 350.0)
    with patch("app.transcription.local._model_is_downloaded", return_value=False):
        r = flask_client.get("/api/model-status")
    entry = r.get_json()["large-v3-turbo"]
    assert entry["downloading"] is True
    assert entry["downloaded_mb"] == 350


def test_model_status_clears_dl_when_downloaded(flask_client, monkeypatch):
    import app.server as srv
    dl = {"large-v3-turbo": {"downloading": False, "downloaded_mb": 0, "error": None}}
    monkeypatch.setattr(srv, "_dl", dl)
    with patch("app.transcription.local._model_is_downloaded", return_value=True):
        flask_client.get("/api/model-status")
    assert "large-v3-turbo" not in dl


# ------------------------------------------------------------------
# /api/download-model
# ------------------------------------------------------------------

def test_download_model_unknown_returns_400(flask_client):
    r = flask_client.post(
        "/api/download-model",
        data=json.dumps({"model": "nonexistent"}),
        content_type="application/json",
    )
    assert r.status_code == 400
    assert "error" in r.get_json()


def test_download_model_already_downloading_is_idempotent(flask_client, monkeypatch):
    import app.server as srv
    dl = {"large-v3-turbo": {"downloading": True, "downloaded_mb": 0, "error": None}}
    monkeypatch.setattr(srv, "_dl", dl)
    with patch("app.transcription.local._model_is_downloaded", return_value=False):
        r = flask_client.post(
            "/api/download-model",
            data=json.dumps({"model": "large-v3-turbo"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    assert dl["large-v3-turbo"]["downloading"] is True  # untouched


def test_download_model_starts_background_download(flask_client, monkeypatch):
    import app.server as srv
    monkeypatch.setattr(srv, "_dl", {})
    called = threading.Event()

    def fake_download(*args, **kwargs):
        called.set()

    with patch("app.transcription.local._model_is_downloaded", return_value=False), \
         patch("faster_whisper.utils.download_model", side_effect=fake_download):
        r = flask_client.post(
            "/api/download-model",
            data=json.dumps({"model": "large-v3-turbo"}),
            content_type="application/json",
        )
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
        assert called.wait(timeout=3), "download_model was never called in background thread"


# ------------------------------------------------------------------
# ui_language — P5.5
# ------------------------------------------------------------------

def test_default_config_has_ui_language_en():
    from app.config import DEFAULTS
    assert DEFAULTS.get("ui_language") == "en"


def test_settings_save_ui_language(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    r = flask_client.post(
        "/settings/save",
        data=json.dumps({"ui_language": "cs"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    config = cfg.load()
    assert config["ui_language"] == "cs"


# ------------------------------------------------------------------
# P6 — Wizard routes
# ------------------------------------------------------------------

def _wizard_client(flask_client, tmp_path, monkeypatch, setup_complete):
    """Helper: write config with given setup_complete value, return flask_client."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": setup_complete, "vault_path": str(tmp_path)})
    return flask_client


def test_index_redirects_to_wizard_when_not_complete(flask_client, tmp_path, monkeypatch):
    _wizard_client(flask_client, tmp_path, monkeypatch, setup_complete=False)
    r = flask_client.get("/")
    assert r.status_code == 302
    assert "/wizard" in r.headers["Location"]


def test_index_served_when_setup_complete(flask_client, tmp_path, monkeypatch):
    _wizard_client(flask_client, tmp_path, monkeypatch, setup_complete=True)
    r = flask_client.get("/")
    assert r.status_code == 200


def test_wizard_page_served_when_not_complete(flask_client, tmp_path, monkeypatch):
    import app.server as srv
    monkeypatch.setattr(srv, "_get_devices", lambda: [])
    _wizard_client(flask_client, tmp_path, monkeypatch, setup_complete=False)
    r = flask_client.get("/wizard")
    assert r.status_code == 200
    assert b"wizard" in r.data.lower()


def test_wizard_redirects_to_index_when_complete(flask_client, tmp_path, monkeypatch):
    _wizard_client(flask_client, tmp_path, monkeypatch, setup_complete=True)
    r = flask_client.get("/wizard")
    assert r.status_code == 302
    assert r.headers["Location"].rstrip("/").endswith("/") or "/" in r.headers["Location"]


def test_wizard_test_llm_missing_key_returns_400(flask_client):
    r = flask_client.post(
        "/wizard/test-llm",
        data=json.dumps({"provider": "anthropic", "key": ""}),
        content_type="application/json",
    )
    assert r.status_code == 400
    assert r.get_json()["ok"] is False


def test_wizard_test_llm_unknown_provider_returns_400(flask_client):
    r = flask_client.post(
        "/wizard/test-llm",
        data=json.dumps({"provider": "grok", "key": "sk-test"}),
        content_type="application/json",
    )
    assert r.status_code == 400
    assert r.get_json()["ok"] is False


def test_wizard_test_llm_auth_error_returns_ok_false(flask_client):
    from app.exceptions import LLMAuthError
    with patch("app.llm.anthropic_provider.test_connection", side_effect=LLMAuthError("bad key")):
        r = flask_client.post(
            "/wizard/test-llm",
            data=json.dumps({"provider": "anthropic", "key": "sk-bad"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is False
    assert "bad key" in data["error"]


def test_wizard_test_llm_success_returns_ok_true(flask_client):
    with patch("app.llm.anthropic_provider.test_connection", return_value=None):
        r = flask_client.post(
            "/wizard/test-llm",
            data=json.dumps({"provider": "anthropic", "key": "sk-valid"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True


def test_wizard_test_recording_returns_filename(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    mock_rec = MagicMock()
    mock_rec.save.side_effect = lambda path: open(path, "wb").close()
    with patch("app.server.Recorder", return_value=mock_rec), \
         patch("app.server._time", MagicMock(time=lambda: 12345, sleep=lambda n: None)):
        r = flask_client.post("/wizard/test-recording")
    assert r.status_code == 200
    data = r.get_json()
    assert "filename" in data
    assert data["filename"].startswith("wizard_test_")


def test_wizard_test_recording_uses_devices_selected_on_page(flask_client, tmp_path, monkeypatch):
    """The dropdowns aren't saved until Done; the test must record with them."""
    _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, output_device=7, input_device=1)
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    mock_rec = MagicMock()
    mock_rec.save.side_effect = lambda path: open(path, "wb").close()
    with patch("app.server.Recorder", return_value=mock_rec) as rec_cls,          patch("app.server._time", MagicMock(time=lambda: 1, sleep=lambda n: None)):
        r = flask_client.post("/wizard/test-recording", data=json.dumps(
            {"output_device": "9", "input_device": None}), content_type="application/json")
    assert r.status_code == 200
    rec_cls.assert_called_once_with(output_device=9, input_device=None)


def test_wizard_test_recording_without_body_uses_saved_devices(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, output_device=7, input_device=1)
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    mock_rec = MagicMock()
    mock_rec.save.side_effect = lambda path: open(path, "wb").close()
    with patch("app.server.Recorder", return_value=mock_rec) as rec_cls,          patch("app.server._time", MagicMock(time=lambda: 1, sleep=lambda n: None)):
        flask_client.post("/wizard/test-recording")
    rec_cls.assert_called_once_with(output_device=7, input_device=1)


def test_wizard_test_recording_rejects_bad_device(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    with patch("app.server.Recorder") as rec_cls:
        r = flask_client.post("/wizard/test-recording", data=json.dumps({"input_device": "-3"}),
                              content_type="application/json")
    assert r.status_code == 400
    rec_cls.assert_not_called()


def test_wizard_test_recording_rejected_while_real_recording_active(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    import app.server as srv
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    with patch("app.recorder.Recorder", return_value=MagicMock()):
        srv._recording_service.start(label="Real meeting")
    try:
        r = flask_client.post("/wizard/test-recording")
        assert r.status_code == 409
    finally:
        srv._recording_service.stop()


def test_wizard_test_recording_cleans_up_on_save_failure(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    mock_rec = MagicMock()
    mock_rec.save.side_effect = RuntimeError("Nothing was recorded.")
    with patch("app.server.Recorder", return_value=mock_rec), \
         patch("app.server._time", MagicMock(time=lambda: 12345, sleep=lambda n: None)):
        r = flask_client.post("/wizard/test-recording")
    assert r.status_code == 500
    assert "error" in r.get_json()
    mock_rec.discard.assert_called()



# -- Wizard test recording: levels, cleanup, translated errors (#141) -------

def _fake_test_recorder():
    rec = MagicMock()
    rec.save.side_effect = lambda path: open(path, "wb").close()
    rec.levels.return_value = {"system": 0.12, "mic": 0.05, "system_bytes": 10, "mic_bytes": 10,
                               "system_silent": False, "mic_silent": False}
    return rec


def test_wizard_test_level_idle(flask_client):
    assert flask_client.get("/wizard/test-level").get_json() == {"recording": False, "system": 0.0, "mic": 0.0}


def test_wizard_test_recording_exposes_recorder_while_it_runs(flask_client, tmp_path, monkeypatch):
    from app.routes import wizard
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    rec = _fake_test_recorder()
    seen = []
    with patch("app.server.Recorder", return_value=rec),          patch("app.server._time", MagicMock(time=lambda: 1, sleep=lambda n: seen.append(wizard._test_recorder))):
        assert flask_client.post("/wizard/test-recording").status_code == 200
    assert seen == [rec]
    assert wizard._test_recorder is None


def test_wizard_test_level_reports_running_test(flask_client, monkeypatch):
    monkeypatch.setattr("app.routes.wizard._test_recorder", _fake_test_recorder())
    assert flask_client.get("/wizard/test-level").get_json() == {"recording": True, "system": 0.12, "mic": 0.05}


def test_wizard_test_recording_replaces_previous_test_file(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    (rec_dir / "wizard_test_1.mp3").write_bytes(b"old")
    (rec_dir / "meeting.mp3").write_bytes(b"real")  # not a test file: kept
    with patch("app.server.Recorder", return_value=_fake_test_recorder()),          patch("app.server._time", MagicMock(time=lambda: 2, sleep=lambda n: None)):
        r = flask_client.post("/wizard/test-recording")
    assert sorted(p.name for p in rec_dir.iterdir()) == ["meeting.mp3", "wizard_test_2.mp3"]
    assert r.get_json()["filename"] == "wizard_test_2.mp3"


def test_wizard_complete_deletes_test_recordings(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False)
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    (rec_dir / "wizard_test_5.mp3").write_bytes(b"x")
    (rec_dir / "meeting.mp3").write_bytes(b"real")
    r = flask_client.post("/wizard/complete", data=json.dumps({
        "generate_notes_default": False, "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert r.status_code == 200
    assert [p.name for p in rec_dir.iterdir()] == ["meeting.mp3"]


@pytest.mark.parametrize("ui, text", [("en", "already running"), ("cs", "už běží")])
def test_wizard_test_recording_busy_message_is_translated(flask_client, tmp_path, monkeypatch, ui, text):
    from app.routes import wizard
    _use_tmp_config(tmp_path, monkeypatch, ui_language=ui)
    assert wizard._test_lock.acquire(blocking=False)  # a test already running
    try:
        with patch("app.server.Recorder") as rec_cls:
            r = flask_client.post("/wizard/test-recording")
    finally:
        wizard._test_lock.release()
    assert r.status_code == 409
    assert text in r.get_json()["error"]
    rec_cls.assert_not_called()


def test_wizard_test_recording_refuses_without_ffmpeg(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, ui_language="cs")
    monkeypatch.setattr("app.routes.wizard.ffmpeg_available", lambda: False)
    with patch("app.server.Recorder") as rec_cls:
        r = flask_client.post("/wizard/test-recording")
    assert r.status_code == 409
    assert "ffmpeg" in r.get_json()["error"] and "Přeinstalujte" in r.get_json()["error"]
    rec_cls.assert_not_called()


def test_wizard_test_recording_failure_hides_exception_text(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, ui_language="en")
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    rec = _fake_test_recorder()
    rec.start.side_effect = OSError("[Errno -9996] Invalid output device")
    with patch("app.server.Recorder", return_value=rec),          patch("app.server._time", MagicMock(time=lambda: 1, sleep=lambda n: None)):
        r = flask_client.post("/wizard/test-recording")
    assert r.status_code == 500
    assert r.get_json()["error"] == "The test recording failed. Check the devices above and try again."
    # the lock is released, so the next test can run
    from app.routes import wizard
    assert wizard._test_lock.acquire(blocking=False)
    wizard._test_lock.release()

def test_wizard_playback_serves_file(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    recordings_dir = tmp_path / "recordings"
    recordings_dir.mkdir()
    (recordings_dir / "wizard_test_123.mp3").write_bytes(b"fakeaudio")
    r = flask_client.get("/wizard/playback/wizard_test_123.mp3")
    assert r.status_code == 200


def test_wizard_playback_path_traversal_blocked(flask_client):
    # Flask normalizes ../config.json before routing; test with a filename that
    # contains ".." as a substring but no slash so Flask passes it to the handler.
    r = flask_client.get("/wizard/playback/..config.json")
    assert r.status_code == 403


def test_wizard_browse_folder_dev_fallback(flask_client):
    r = flask_client.post("/wizard/browse-folder")
    assert r.status_code == 200
    data = r.get_json()
    assert data["dev_mode"] is True
    assert "path" in data


def test_wizard_complete_sets_setup_complete(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": False})
    with patch("app.llm.anthropic_provider.keyring.set_password"):
        r = flask_client.post(
            "/wizard/complete",
            data=json.dumps({
                "llm_provider": "anthropic",
                "llm_key": "sk-ant-test",
                "whisper_model": "large-v3-turbo",
                "vault_path": str(tmp_path / "notes"),
            }),
            content_type="application/json",
        )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    saved = cfg.load()
    assert saved["setup_complete"] is True
    assert saved["vault_path"] == str(tmp_path / "notes")
    assert saved["llm_provider"] == "anthropic"



# -- Wizard step order (#126) ----------------------------------------------

def _wizard_html(flask_client, tmp_path, monkeypatch, **overrides):
    import app.server as srv
    monkeypatch.setattr(srv, "_get_devices", lambda: [])
    _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, **overrides)
    return flask_client.get("/wizard").get_data(as_text=True)


def test_wizard_step_order_per_mode(flask_client, tmp_path, monkeypatch):
    import re
    html = _wizard_html(flask_client, tmp_path, monkeypatch)
    assert "notes:      ['welcome', 'audio', 'mode', 'model', 'llm', 'folder']" in html
    assert "transcript: ['welcome', 'audio', 'mode', 'model', 'folder']" in html
    # every step in the paths exists, once, in the same order in the markup
    assert re.findall(r'id="step-(\w+)"', html) == ["welcome", "audio", "mode", "model", "llm", "folder"]


def _step(html, name):
    start = html.index(f'id="step-{name}"')
    return html[start:html.index('class="wizard-step"', start + 1)] if name != "folder" else html[start:]


def test_wizard_mode_step_has_no_provider_ui(flask_client, tmp_path, monkeypatch):
    html = _wizard_html(flask_client, tmp_path, monkeypatch)
    mode = _step(html, "mode")
    assert 'name="wizard-mode"' in mode
    assert 'name="wizard-provider"' not in mode and "wizard-llm-key" not in mode
    llm = _step(html, "llm")
    assert 'name="wizard-provider"' in llm and 'id="wizard-llm-key"' in llm
    assert 'id="wizard-notes-language"' in llm  # notes language moved to the provider step
    assert "skipLlm" not in html  # "Skip for now" is gone


def test_wizard_preselects_transcript_only_on_rerun(flask_client, tmp_path, monkeypatch):
    html = _wizard_html(flask_client, tmp_path, monkeypatch, generate_notes_default=False)
    assert 'value="transcript" checked' in html
    assert 'value="notes" checked' not in html


def test_wizard_tells_page_which_providers_have_a_stored_key(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: provider == "openai")
    html = _wizard_html(flask_client, tmp_path, monkeypatch)
    assert 'const STORED_KEYS = {"anthropic": false, "mistral": false, "openai": true};' in html



def test_wizard_language_switch_marks_current_language(flask_client, tmp_path, monkeypatch):
    html = _wizard_html(flask_client, tmp_path, monkeypatch, ui_language="cs")
    assert 'id="wizard-lang"' in html
    assert 'lang="cs" aria-pressed="true"' in html
    assert 'lang="en" aria-pressed="false"' in html


def test_wizard_ui_language_switch_during_setup(flask_client, tmp_path, monkeypatch):
    from app import server
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, ui_language="en", language="en")
    tray = MagicMock()
    monkeypatch.setattr(server._recording_service, "_tray", tray)
    r = flask_client.post("/wizard/ui-language", data=json.dumps({"ui_language": "cs"}),
                          content_type="application/json")
    assert r.get_json()["ok"] is True
    saved = cfg.load()
    # the meeting language follows during setup; the model step shows it to confirm
    assert (saved["ui_language"], saved["language"], saved["language_name"]) == ("cs", "cs", "Czech")
    tray.refresh_menu.assert_called_once()


def test_wizard_ui_language_switch_on_rerun_keeps_meeting_language(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=True, ui_language="cs", language="cs")
    flask_client.post("/wizard/ui-language", data=json.dumps({"ui_language": "en"}),
                      content_type="application/json")
    saved = cfg.load()
    assert (saved["ui_language"], saved["language"]) == ("en", "cs")


def test_wizard_ui_language_rejects_unknown(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, ui_language="en")
    r = flask_client.post("/wizard/ui-language", data=json.dumps({"ui_language": "de"}),
                          content_type="application/json")
    assert r.status_code == 400
    assert cfg.load()["ui_language"] == "en"

def test_wizard_complete_refuses_notes_without_key(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False)
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: False)
    r = flask_client.post("/wizard/complete", data=json.dumps({
        "generate_notes_default": True, "llm_provider": "anthropic", "llm_key": "",
        "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert r.status_code == 400
    assert "API key" in r.get_json()["error"]
    assert cfg.load()["setup_complete"] is False


def test_wizard_complete_notes_with_stored_key(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False)
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: provider == "mistral")
    r = flask_client.post("/wizard/complete", data=json.dumps({
        "generate_notes_default": True, "llm_provider": "mistral",
        "notes_language": "en", "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert r.status_code == 200
    saved = cfg.load()
    assert (saved["llm_provider"], saved["notes_language"], saved["generate_notes_default"]) == ("mistral", "en", True)


def test_wizard_complete_ignores_bad_notes_language(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, notes_language="same")
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: True)
    flask_client.post("/wizard/complete", data=json.dumps({
        "notes_language": "auto", "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert cfg.load()["notes_language"] == "same"


def test_wizard_complete_transcript_only_keeps_provider(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, llm_provider="openai")
    r = flask_client.post("/wizard/complete", data=json.dumps({
        "generate_notes_default": False, "llm_provider": "mistral",
        "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert r.status_code == 200
    assert cfg.load()["llm_provider"] == "openai"


def test_wizard_complete_rejects_unknown_provider(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, setup_complete=False)
    r = flask_client.post("/wizard/complete", data=json.dumps({
        "llm_provider": "acme", "llm_key": "k", "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert r.status_code == 400

def test_wizard_reset_sets_setup_complete_false(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True})
    r = flask_client.post("/wizard/reset")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    assert cfg.load()["setup_complete"] is False


# ------------------------------------------------------------------
# P7 — Recordings size + cleanup
# ------------------------------------------------------------------

def test_recordings_size_no_dir_returns_zero(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    r = flask_client.get("/recordings/size")
    assert r.status_code == 200
    data = r.get_json()
    assert data["size_mb"] == 0


def test_recordings_size_sums_mp3s(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    rdir.mkdir()
    (rdir / "a.mp3").write_bytes(b"x" * 1024 * 512)  # 0.5 MB
    (rdir / "b.mp3").write_bytes(b"x" * 1024 * 512)  # 0.5 MB
    (rdir / "c.txt").write_bytes(b"x" * 1024 * 1024)  # ignored
    r = flask_client.get("/recordings/size")
    data = r.get_json()
    assert data["size_mb"] == 1.0


def test_recordings_cleanup_deletes_done_job_files(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    rdir.mkdir()
    mp3 = rdir / "done_job.mp3"
    mp3.write_bytes(b"audio")
    job_id = q.create_job(label="test")
    q.update_job(job_id, audio_path=str(mp3))
    q.set_status(job_id, "queued")
    q.set_status(job_id, "done")
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    data = r.get_json()
    assert data["deleted"] == 1
    assert not mp3.exists()


def test_recordings_cleanup_keeps_active_job_files(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    rdir.mkdir()
    mp3 = rdir / "active_job.mp3"
    mp3.write_bytes(b"audio")
    job_id = q.create_job(label="active")
    q.update_job(job_id, audio_path=str(mp3))
    q.set_status(job_id, "queued")
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    data = r.get_json()
    assert data["deleted"] == 0
    assert mp3.exists()


# ------------------------------------------------------------------
# #52 — recordings/.partial/ accounting (in-progress + crash-orphaned WAVs)
# ------------------------------------------------------------------

def test_recordings_size_includes_partial_wavs(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    (rdir / ".partial").mkdir(parents=True)
    (rdir / ".partial" / "job1.system.wav").write_bytes(b"x" * 1024 * 512)  # 0.5 MB
    r = flask_client.get("/recordings/size")
    data = r.get_json()
    assert data["size_mb"] == 0.5


def test_recordings_cleanup_sweeps_orphan_partial(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    (rdir / ".partial").mkdir(parents=True)
    wav = rdir / ".partial" / "no-such-job.system.wav"
    wav.write_bytes(b"audio")
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    assert r.get_json()["deleted"] == 1
    assert not wav.exists()


def test_recordings_cleanup_keeps_partial_for_active_recording_job(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    (rdir / ".partial").mkdir(parents=True)
    job_id = q.create_job(label="in progress")  # status defaults to 'recording'
    wav = rdir / ".partial" / f"{job_id}.system.wav"
    wav.write_bytes(b"audio")
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    assert r.get_json()["deleted"] == 0
    assert wav.exists()


def test_recordings_cleanup_keeps_partial_for_error_job_without_audio(flask_client, tmp_path, monkeypatch):
    """#88: an 'error' job whose mix failed has only its partials — cleanup
    must not delete the last copy of the meeting."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    (rdir / ".partial").mkdir(parents=True)
    job_id = q.create_job(label="mix failed")
    q.update_job(job_id, status="error")
    wav = rdir / ".partial" / f"{job_id}.system.wav"
    wav.write_bytes(b"audio")
    r = flask_client.post("/recordings/cleanup")
    assert r.get_json()["deleted"] == 0
    assert wav.exists()


# ------------------------------------------------------------------
# P7 — settings/save accepts new fields
# ------------------------------------------------------------------

def test_settings_save_accepts_auto_delete(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True})
    r = flask_client.post(
        "/settings/save",
        data=json.dumps({"auto_delete_recordings": True, "max_recordings_gb": 3.0}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    saved = cfg.load()
    assert saved["auto_delete_recordings"] is True
    assert saved["max_recordings_gb"] == 3.0


@pytest.mark.parametrize("payload", [
    {"max_recordings_gb": "lots"},
    {"max_recordings_gb": -1},
    {"max_recordings_gb": "nan"},
    {"output_device": "speakers"},
    {"input_device": -3},
])
def test_settings_save_rejects_invalid_values_without_saving(flask_client, tmp_path, monkeypatch, payload):
    """#100: bad input is a 400 with a message, and nothing is written."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True, "vault_path": "C:/vault"})
    before = cfg.load()
    r = flask_client.post("/settings/save",
                          data=json.dumps({**payload, "vault_path": "C:/other"}),
                          content_type="application/json")
    assert r.status_code == 400
    assert "Invalid setting" in r.get_json()["error"]
    assert cfg.load() == before


def test_wizard_complete_rejects_invalid_device(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": False})
    r = flask_client.post("/wizard/complete",
                          data=json.dumps({"output_device": "abc"}),
                          content_type="application/json")
    assert r.status_code == 400
    assert cfg.load()["setup_complete"] is False


def test_wizard_routes_hold_config_lock(flask_client, tmp_path, monkeypatch):
    """#99: wizard writes go through cfg.lock(), like /settings/save."""
    import contextlib
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS})
    entered = []

    @contextlib.contextmanager
    def _spy_lock():
        entered.append(True)
        yield

    monkeypatch.setattr(cfg, "lock", _spy_lock)
    flask_client.post("/wizard/complete", data=json.dumps({"generate_notes_default": False}),
                      content_type="application/json")
    flask_client.post("/wizard/reset")
    assert len(entered) == 2


def test_settings_save_accepts_check_updates(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True})
    r = flask_client.post(
        "/settings/save",
        data=json.dumps({"check_updates": False}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert cfg.load()["check_updates"] is False


def test_settings_save_accepts_glossary_suggestions(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True})
    r = flask_client.post(
        "/settings/save",
        data=json.dumps({"glossary_suggestions": False}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert cfg.load()["glossary_suggestions"] is False


# ------------------------------------------------------------------
# P7 — test-llm-stored
# ------------------------------------------------------------------

def test_test_llm_stored_no_key_returns_false(flask_client, monkeypatch):
    with patch("app.llm.anthropic_provider._get_api_key", return_value=""):
        r = flask_client.post(
            "/api/test-llm-stored",
            data=json.dumps({"provider": "anthropic"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is False
    assert "key" in data["error"].lower() or "klíč" in data["error"].lower()


# ------------------------------------------------------------------
# P7 — update-check
# ------------------------------------------------------------------

def test_update_check_mocked_response(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True})

    fake_release = json.dumps({"tag_name": "v9.9.9", "html_url": "https://github.com/kjarkovska/note-taker/releases/tag/v9.9.9"}).encode()

    class _FakeResp:
        def read(self): return fake_release
        def __enter__(self): return self
        def __exit__(self, *a): pass

    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        r = flask_client.post("/update-check")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["update_available"] is True
    assert data["version"] == "9.9.9"


def test_update_check_no_update_available(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    from app.version import VERSION
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True})

    fake_release = json.dumps({"tag_name": f"v{VERSION}", "html_url": "https://github.com/"}).encode()

    class _FakeResp:
        def read(self): return fake_release
        def __enter__(self): return self
        def __exit__(self, *a): pass

    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        r = flask_client.post("/update-check")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["update_available"] is False


def test_update_check_network_error_returns_500(flask_client):
    with patch("urllib.request.urlopen", side_effect=Exception("timeout")):
        r = flask_client.post("/update-check")
    assert r.status_code == 500
    assert r.get_json()["ok"] is False


def test_update_check_github_404_returns_ok_no_update(flask_client, tmp_path, monkeypatch):
    import urllib.error
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True})
    with patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError(
        url=None, code=404, msg="Not Found", hdrs=None, fp=None
    )):
        r = flask_client.post("/update-check")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["update_available"] is False


# ------------------------------------------------------------------
# P9 — api-key-status
# ------------------------------------------------------------------

def test_api_key_status_returns_masked_hint_when_key_present(flask_client):
    with patch("keyring.get_password", return_value="sk-ant-api03-verylongkeyhere"):
        r = flask_client.get("/api-key-status")
    assert r.status_code == 200
    data = r.get_json()
    assert set(data.keys()) >= {"anthropic", "openai", "mistral"}
    assert "••••••••" in data["anthropic"]
    assert data["anthropic"].startswith("sk-a")
    assert data["anthropic"].endswith("here")


def test_api_key_status_returns_none_when_no_key(flask_client):
    with patch("keyring.get_password", return_value=None):
        r = flask_client.get("/api-key-status")
    assert r.status_code == 200
    data = r.get_json()
    assert data["anthropic"] is None
    assert data["openai"] is None
    assert data["mistral"] is None


def test_test_llm_stored_unknown_provider_returns_400(flask_client):
    r = flask_client.post(
        "/api/test-llm-stored",
        data=json.dumps({"provider": "unknown"}),
        content_type="application/json",
    )
    assert r.status_code == 400


def test_test_llm_stored_success_returns_ok_true(flask_client):
    with patch("app.llm.anthropic_provider._get_api_key", return_value="sk-stored"), \
         patch("app.llm.anthropic_provider.test_connection", return_value=None):
        r = flask_client.post(
            "/api/test-llm-stored",
            data=json.dumps({"provider": "anthropic"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True


def test_test_llm_stored_auth_error_returns_ok_false(flask_client):
    from app.exceptions import LLMAuthError
    with patch("app.llm.anthropic_provider._get_api_key", return_value="sk-bad"), \
         patch("app.llm.anthropic_provider.test_connection", side_effect=LLMAuthError("bad key")):
        r = flask_client.post(
            "/api/test-llm-stored",
            data=json.dumps({"provider": "anthropic"}),
            content_type="application/json",
        )
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is False
    assert "bad key" in data["error"]


def test_recordings_cleanup_deletes_error_job_files(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    rdir.mkdir()
    mp3 = rdir / "error_job.mp3"
    mp3.write_bytes(b"audio")
    job_id = q.create_job(label="errored")
    q.update_job(job_id, audio_path=str(mp3))
    q.set_status(job_id, "queued")
    q.update_job(job_id, status="error")
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    assert r.get_json()["deleted"] == 1
    assert not mp3.exists()


def test_recordings_cleanup_deletes_orphaned_files(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    rdir.mkdir()
    mp3 = rdir / "orphan.mp3"
    mp3.write_bytes(b"audio")
    # No job created — file is orphaned
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    assert r.get_json()["deleted"] == 1
    assert not mp3.exists()


def test_recordings_cleanup_keeps_file_when_keep_audio_set(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    rdir.mkdir()
    mp3 = rdir / "kept.mp3"
    mp3.write_bytes(b"audio")
    job_id = q.create_job(label="keep this")
    q.update_job(job_id, audio_path=str(mp3), keep_audio=1)
    q.set_status(job_id, "queued")
    q.set_status(job_id, "done")
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    assert r.get_json()["deleted"] == 0
    assert mp3.exists()


def test_recordings_cleanup_returns_freed_mb(flask_client, tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    rdir = tmp_path / "recordings"
    rdir.mkdir()
    mp3 = rdir / "big.mp3"
    mp3.write_bytes(b"x" * 1024 * 1024)  # 1 MB
    job_id = q.create_job(label="big job")
    q.update_job(job_id, audio_path=str(mp3))
    q.set_status(job_id, "queued")
    q.set_status(job_id, "done")
    r = flask_client.post("/recordings/cleanup")
    assert r.status_code == 200
    data = r.get_json()
    assert data["deleted"] == 1
    assert data["freed_mb"] == 1.0


# ------------------------------------------------------------------
# route_stop — scratch notes persisted before stopping
# ------------------------------------------------------------------

def test_route_stop_saves_scratch_notes_before_stopping(flask_client, monkeypatch):
    import app.server as srv

    job_id = q.create_job(label="live meeting")
    monkeypatch.setattr(srv._recording_service, '_current_job_id', job_id)
    monkeypatch.setattr(srv, 'stop_recording',
                        lambda: {"job_id": job_id, "audio_path": "/fake.mp3"})

    r = flask_client.post(
        "/stop",
        data=json.dumps({"scratch_notes": "budget approved, next steps: TBD"}),
        content_type="application/json",
    )
    assert r.status_code == 200
    job = q.get_job(job_id)
    assert job["scratch_notes"] == "budget approved, next steps: TBD"


# ------------------------------------------------------------------
# Prompts status route
# ------------------------------------------------------------------

def test_prompts_status_route(flask_client, monkeypatch, tmp_path):
    import app.prompts as pm
    monkeypatch.setattr(pm, "_user_dir", lambda: str(tmp_path / "prompts"))
    r = flask_client.get("/api/prompts-status")
    assert r.status_code == 200
    data = r.get_json()
    assert isinstance(data, list)
    assert {e["name"] for e in data} == set(pm._PROMPTS.keys())
    assert all(e["status"] == "default" for e in data)


# ------------------------------------------------------------------
# Blueprint refactor guards (#18) — the split into app/routes/ must be a pure
# move: same routes, same methods, same app.server surface for main.py, and
# no blueprint may defeat monkeypatch.setattr(srv, ...) by importing a name
# directly out of app.server instead of reading it off the module at call time.
# ------------------------------------------------------------------

_EXPECTED_ROUTES = {
    ("/", ("GET",)),
    ("/api-key", ("POST",)),
    ("/api-key-status", ("GET",)),
    ("/api/download-model", ("POST",)),
    ("/api/languages", ("GET",)),
    ("/api/model-status", ("GET",)),
    ("/api/prompts-status", ("GET",)),
    ("/api/templates", ("GET",)),
    ("/api/test-llm-stored", ("POST",)),
    ("/autostart", ("GET",)),
    ("/autostart", ("POST",)),
    ("/import-audio", ("POST",)),
    ("/import-transcript", ("POST",)),
    ("/jobs", ("DELETE",)),
    ("/jobs", ("GET",)),
    ("/jobs/<job_id>", ("DELETE",)),
    ("/jobs/<job_id>/audio", ("POST",)),
    ("/jobs/<job_id>/context", ("POST",)),
    ("/jobs/<job_id>/glossary", ("POST",)),
    ("/jobs/<job_id>/open", ("POST",)),  # added after the split (#45)
    ("/jobs/<job_id>/generate-notes", ("POST",)),  # added after the split (#82)
    ("/jobs/<job_id>/retry", ("POST",)),
    ("/level", ("GET",)),
    ("/open-glossary", ("POST",)),
    ("/open-log", ("POST",)),
    ("/open-prompts-folder", ("POST",)),
    ("/open-url", ("POST",)),
    ("/recordings/cleanup", ("POST",)),
    ("/recordings/size", ("GET",)),
    ("/settings", ("GET",)),
    ("/settings/save", ("POST",)),
    ("/start", ("POST",)),
    ("/static/<path:filename>", ("GET",)),
    ("/status", ("GET",)),
    ("/stop", ("POST",)),
    ("/update-check", ("POST",)),
    ("/update-status", ("GET",)),
    ("/wizard", ("GET",)),
    ("/wizard/browse-folder", ("POST",)),
    ("/wizard/complete", ("POST",)),
    ("/wizard/playback/<filename>", ("GET",)),
    ("/wizard/reset", ("POST",)),
    ("/wizard/test-llm", ("POST",)),
    ("/wizard/test-recording", ("POST",)),
    ("/wizard/test-level", ("GET",)),
    ("/wizard/ui-language", ("POST",)),
}


def test_url_map_matches_expected_routes():
    """The blueprint split must be a pure move — same 40 routes (39 + static),
    same methods, verified against a dump of the pre-refactor url_map."""
    import app.server as srv
    actual = {
        (r.rule, tuple(sorted(m for m in r.methods if m not in ("HEAD", "OPTIONS"))))
        for r in srv.app.url_map.iter_rules()
    }
    assert actual == _EXPECTED_ROUTES


def test_main_py_surface_intact():
    """app/main.py does `from app import server` and calls these directly —
    the split must not move them behind a create_app() or otherwise change
    this module's importable surface."""
    import app.server as srv
    from flask import Flask
    assert isinstance(srv.app, Flask)
    for name in ("run", "set_tray", "set_on_recording", "start_recording", "stop_recording"):
        assert callable(getattr(srv, name))


def test_blueprints_registered():
    import app.server as srv
    assert set(srv.app.blueprints) == {
        "pages", "recording", "jobs", "settings_api",
        "llm_keys", "prompts_glossary", "updates", "wizard",
    }


def test_no_route_module_imports_server_symbols():
    """Blueprint modules must reach shared state via `server.X` at call time
    (late binding), not `from app.server import X` (binds at import time and
    silently defeats every monkeypatch.setattr(srv, ...) in this file).

    Scans the 8 leaf blueprint modules only — app/routes/__init__.py is the
    registrar (it imports the leaves, not app.server) and its docstring
    explains this very rule, which would false-positive a naive `*.py` glob.
    """
    import pathlib
    routes_dir = pathlib.Path(__file__).resolve().parent.parent / "app" / "routes"
    leaf_modules = [
        "pages.py", "recording.py", "jobs.py", "settings_api.py",
        "llm_keys.py", "prompts_glossary.py", "updates.py", "wizard.py",
    ]
    offenders = [
        name for name in leaf_modules
        if "from app.server import" in (routes_dir / name).read_text(encoding="utf-8")
    ]
    assert offenders == []


@pytest.mark.parametrize("path,blueprint", [
    ("/", "pages"),
    ("/status", "recording"),
    ("/jobs", "jobs"),
    ("/api/languages", "settings_api"),
    ("/api-key-status", "llm_keys"),
    ("/api/prompts-status", "prompts_glossary"),
    ("/update-status", "updates"),
    ("/wizard", "wizard"),
])
def test_host_guard_covers_every_blueprint(flask_client, path, blueprint):
    """The DNS-rebinding guard is app-level (@app.before_request), so it must
    keep covering every blueprint after the split — one representative GET
    route per blueprint, spoofed Host header."""
    r = flask_client.get(path, headers={"Host": "evil.com"})
    assert r.status_code == 403


# ------------------------------------------------------------------
# /jobs/<id>/open — open note / transcript (#45)
# ------------------------------------------------------------------

def _job_with_files(tmp_vault, note=True, transcript=True):
    import os
    note_path = os.path.join(str(tmp_vault), "Other", "2026-12-05 Sync.md")
    tr_path = os.path.join(str(tmp_vault), "FuseMark", "Transcripts", "2026-12-05 Sync.md")
    for p, make in ((note_path, note), (tr_path, transcript)):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if make:
            with open(p, "w", encoding="utf-8") as f:
                f.write("# x")
    job_id = q.create_job(label="Sync")
    q.update_job(job_id, status="done", output_note_path=note_path, transcript_path=tr_path)
    return job_id, note_path, tr_path


@pytest.mark.parametrize("what,index", [("note", 1), ("transcript", 2)])
def test_job_open_opens_the_stored_file(flask_client, tmp_vault, what, index):
    created = _job_with_files(tmp_vault)
    with patch("app.notes.open_in_notes_app") as mock_open:
        r = flask_client.post(f"/jobs/{created[0]}/open", json={"what": what})
    assert r.status_code == 200
    mock_open.assert_called_once_with(created[index], str(tmp_vault))


def test_job_open_missing_file_returns_file_missing(flask_client, tmp_vault):
    job_id, _, _ = _job_with_files(tmp_vault, note=False)
    with patch("app.notes.open_in_notes_app") as mock_open:
        r = flask_client.post(f"/jobs/{job_id}/open", json={"what": "note"})
    assert r.status_code == 404
    assert r.get_json()["error"] == "file_missing"
    mock_open.assert_not_called()


def test_job_open_refuses_a_path_outside_the_vault(flask_client, tmp_vault, tmp_path_factory):
    outside = tmp_path_factory.mktemp("not_the_vault") / "elsewhere.md"
    outside.write_text("x", encoding="utf-8")
    job_id = q.create_job(label="x")
    q.update_job(job_id, status="done", output_note_path=str(outside))
    with patch("app.notes.open_in_notes_app") as mock_open:
        r = flask_client.post(f"/jobs/{job_id}/open", json={"what": "note"})
    assert r.status_code == 403
    mock_open.assert_not_called()


def test_job_open_rejects_unknown_target_and_job(flask_client, tmp_vault):
    job_id, _, _ = _job_with_files(tmp_vault)
    assert flask_client.post(f"/jobs/{job_id}/open", json={"what": "audio"}).status_code == 400
    assert flask_client.post("/jobs/nope/open", json={"what": "note"}).status_code == 404


def test_jobs_list_reports_whether_result_files_exist(flask_client, tmp_vault):
    job_id, _, _ = _job_with_files(tmp_vault, note=False)
    job = next(j for j in flask_client.get("/jobs").get_json() if j["id"] == job_id)
    assert job["note_exists"] is False
    assert job["transcript_exists"] is True


def test_job_retry_clears_error_code(flask_client):
    job_id = q.create_job(label="x")
    q.update_job(job_id, status="error", transcript="t", error_message="boom", error_code="unknown")
    assert flask_client.post(f"/jobs/{job_id}/retry").status_code == 200
    job = q.get_job(job_id)
    assert job["error_code"] is None and job["error_message"] is None


def test_jobs_list_has_audio_only_when_a_recording_is_on_disk(flask_client, tmp_path):
    rec = tmp_path / "rec.mp3"
    rec.write_bytes(b"x")
    with_audio = q.create_job(label="recorded")
    q.update_job(with_audio, status="done", audio_path=str(rec))
    imported = q.create_job(label="imported")
    q.update_job(imported, status="done", transcript="t")
    gone = q.create_job(label="auto-deleted")
    q.update_job(gone, status="done", audio_path=str(tmp_path / "deleted.mp3"))

    jobs = {j["id"]: j for j in flask_client.get("/jobs").get_json()}
    assert jobs[with_audio]["has_audio"] is True
    assert jobs[imported]["has_audio"] is False
    assert jobs[gone]["has_audio"] is False


# ------------------------------------------------------------------
# DELETE /jobs/<id> with "also delete files" (#45)
# ------------------------------------------------------------------

def _removable_job(tmp_vault, monkeypatch, tmp_path):
    import app.config as cfg
    data_dir = tmp_path / "data"
    (data_dir / "recordings").mkdir(parents=True)
    monkeypatch.setattr(cfg, "DATA_DIR", str(data_dir))
    job_id, note, transcript = _job_with_files(tmp_vault)
    audio = data_dir / "recordings" / f"{job_id}.mp3"
    audio.write_bytes(b"mp3")
    q.update_job(job_id, audio_path=str(audio))
    return job_id, note, transcript, str(audio)


def test_remove_without_body_only_removes_the_job(flask_client, tmp_vault, monkeypatch, tmp_path):
    job_id, note, transcript, audio = _removable_job(tmp_vault, monkeypatch, tmp_path)
    with patch("app.utils.send_to_recycle_bin") as recycle:
        r = flask_client.delete(f"/jobs/{job_id}")
    assert r.status_code == 200
    recycle.assert_not_called()
    assert q.get_job(job_id) is None


def test_remove_recycles_only_the_ticked_files(flask_client, tmp_vault, monkeypatch, tmp_path):
    job_id, note, transcript, audio = _removable_job(tmp_vault, monkeypatch, tmp_path)
    with patch("app.utils.send_to_recycle_bin") as recycle:
        r = flask_client.delete(f"/jobs/{job_id}", json={"note": True, "transcript": False, "audio": True})
    assert r.status_code == 200
    assert [c.args[0] for c in recycle.call_args_list] == [note, audio]
    assert q.get_job(job_id) is None


def test_remove_keeps_the_job_when_recycling_fails(flask_client, tmp_vault, monkeypatch, tmp_path):
    job_id, *_ = _removable_job(tmp_vault, monkeypatch, tmp_path)
    with patch("app.utils.send_to_recycle_bin", side_effect=OSError("locked")):
        r = flask_client.delete(f"/jobs/{job_id}", json={"note": True})
    assert r.status_code == 500
    assert r.get_json()["failed"] == ["note"]
    assert q.get_job(job_id) is not None


def test_remove_never_recycles_a_file_outside_the_vault(flask_client, tmp_vault, tmp_path_factory):
    outside = tmp_path_factory.mktemp("not_the_vault") / "important.md"
    outside.write_text("keep me", encoding="utf-8")
    job_id = q.create_job(label="x")
    q.update_job(job_id, status="done", output_note_path=str(outside))
    with patch("app.utils.send_to_recycle_bin") as recycle:
        r = flask_client.delete(f"/jobs/{job_id}", json={"note": True})
    assert r.status_code == 500
    recycle.assert_not_called()
    assert outside.exists()
    assert q.get_job(job_id) is not None


def test_remove_refuses_a_running_job(flask_client):
    job_id = q.create_job(label="x")
    q.update_job(job_id, status="transcribing")
    with patch("app.utils.send_to_recycle_bin") as recycle:
        r = flask_client.delete(f"/jobs/{job_id}", json={"audio": True})
    assert r.status_code == 409
    recycle.assert_not_called()
    assert q.get_job(job_id) is not None


def test_remove_of_unknown_job_is_a_no_op(flask_client):
    assert flask_client.delete("/jobs/nope").status_code == 200


@pytest.mark.skipif(
    __import__("os").environ.get("FUSEMARK_TEST_RECYCLE") != "1",
    reason="real Recycle Bin call — opt in with FUSEMARK_TEST_RECYCLE=1 (leaves a file in the bin)",
)
def test_send_to_recycle_bin_moves_file_away(tmp_path):
    """Real shell call — the file leaves its folder (lands in the Recycle Bin)."""
    from app.utils import send_to_recycle_bin
    f = tmp_path / "fusemark-test-recycle.md"
    f.write_text("x", encoding="utf-8")
    send_to_recycle_bin(str(f))
    assert not f.exists()
    with pytest.raises(FileNotFoundError):
        send_to_recycle_bin(str(f))


# ------------------------------------------------------------------
# Transcript-only mode (#82)
# ------------------------------------------------------------------

def _use_tmp_config(tmp_path, monkeypatch, **overrides):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "setup_complete": True, **overrides})
    return cfg


def test_start_recording_without_choice_uses_config_default(tmp_path, monkeypatch):
    from app import server
    _use_tmp_config(tmp_path, monkeypatch, generate_notes_default=False)
    svc = MagicMock()
    svc.start.return_value = {"ok": True, "job_id": "j"}
    monkeypatch.setattr(server, "_recording_service", svc)
    server.start_recording(label="tray")
    assert svc.start.call_args.kwargs["generate_notes"] is False


def test_start_recording_explicit_choice_overrides_default(tmp_path, monkeypatch):
    from app import server
    _use_tmp_config(tmp_path, monkeypatch, generate_notes_default=False)
    svc = MagicMock()
    svc.start.return_value = {"ok": True, "job_id": "j"}
    monkeypatch.setattr(server, "_recording_service", svc)
    server.start_recording(generate_notes=True)
    assert svc.start.call_args.kwargs["generate_notes"] is True


def test_import_audio_generate_notes_off(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    data = {"audio": (io.BytesIO(b"\x00" * 16), "clip.wav"), "generate_notes": "0"}
    r = flask_client.post("/import-audio", data=data, content_type="multipart/form-data")
    assert q.get_job(r.get_json()["job_id"])["generate_notes"] == 0


def test_import_audio_generate_notes_follows_config_default(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, generate_notes_default=False)
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    data = {"audio": (io.BytesIO(b"\x00" * 16), "clip.wav")}
    r = flask_client.post("/import-audio", data=data, content_type="multipart/form-data")
    assert q.get_job(r.get_json()["job_id"])["generate_notes"] == 0


def _transcript_only_job(**fields):
    job_id = q.create_job(label="t")
    q.set_status(job_id, "queued")
    q.set_status(job_id, "done")
    q.update_job(job_id, generate_notes=0, transcript="hello", **fields)
    return job_id


def test_generate_notes_requeues_job(flask_client, monkeypatch):
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: True)
    job_id = _transcript_only_job(retry_count=3, error_code="x")
    r = flask_client.post(f"/jobs/{job_id}/generate-notes")
    assert r.status_code == 200
    job = q.get_job(job_id)
    assert job["status"] == "queued"
    assert job["generate_notes"] == 1
    assert job["retry_count"] == 0
    assert not job["error_code"]


def test_generate_notes_unknown_job_404(flask_client):
    assert flask_client.post("/jobs/nope/generate-notes").status_code == 404


def test_generate_notes_refuses_job_with_note(flask_client, monkeypatch):
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: True)
    job_id = _transcript_only_job(output_note_path="n.md")
    assert flask_client.post(f"/jobs/{job_id}/generate-notes").status_code == 409


def test_generate_notes_refuses_unfinished_job(flask_client, monkeypatch):
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: True)
    job_id = q.create_job(label="t")
    q.update_job(job_id, transcript="hello")
    assert flask_client.post(f"/jobs/{job_id}/generate-notes").status_code == 409


def test_generate_notes_refuses_without_transcript(flask_client, monkeypatch):
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: True)
    job_id = _transcript_only_job()
    q.update_job(job_id, transcript="  ")
    assert flask_client.post(f"/jobs/{job_id}/generate-notes").status_code == 409


def test_generate_notes_needs_api_key(flask_client, monkeypatch):
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: False)
    job_id = _transcript_only_job()
    r = flask_client.post(f"/jobs/{job_id}/generate-notes")
    assert r.status_code == 400
    assert r.get_json()["error"] == "no_api_key"
    assert q.get_job(job_id)["status"] == "done"


def test_settings_save_generate_notes_default(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch)
    flask_client.post("/settings/save", data=json.dumps({"generate_notes_default": False}),
                      content_type="application/json")
    assert cfg.load()["generate_notes_default"] is False


def test_wizard_complete_transcript_only(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False)
    r = flask_client.post("/wizard/complete", data=json.dumps({
        "generate_notes_default": False,
        "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert r.status_code == 200
    saved = cfg.load()
    assert saved["generate_notes_default"] is False
    assert saved["setup_complete"] is True


def test_index_hides_import_transcript_when_transcript_only_without_key(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, generate_notes_default=False)
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: False)
    html = flask_client.get("/").get_data(as_text=True)
    assert "openImportModal()" not in html
    assert "openAudioModal()" in html


def test_index_shows_import_transcript_with_key(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, generate_notes_default=False)
    monkeypatch.setattr("app.llm.has_api_key", lambda provider=None: True)
    html = flask_client.get("/").get_data(as_text=True)
    assert "openImportModal()" in html


# ------------------------------------------------------------------
# Meeting / notes language (#116)
# ------------------------------------------------------------------

def test_start_route_passes_valid_meeting_language(flask_client, monkeypatch):
    from app import server
    svc = MagicMock()
    svc.start.return_value = {"ok": True, "job_id": "j"}
    monkeypatch.setattr(server, "_recording_service", svc)
    flask_client.post("/start", data=json.dumps({"meeting_language": "en"}), content_type="application/json")
    assert svc.start.call_args.kwargs["meeting_language"] == "en"


def test_start_route_ignores_unknown_meeting_language(flask_client, monkeypatch):
    from app import server
    svc = MagicMock()
    svc.start.return_value = {"ok": True, "job_id": "j"}
    monkeypatch.setattr(server, "_recording_service", svc)
    flask_client.post("/start", data=json.dumps({"meeting_language": "xx"}), content_type="application/json")
    assert svc.start.call_args.kwargs["meeting_language"] is None


def test_import_audio_stores_meeting_language(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.DATA_DIR", str(tmp_path))
    data = {"audio": (io.BytesIO(b"\x00" * 16), "clip.wav"), "meeting_language": "en"}
    r = flask_client.post("/import-audio", data=data, content_type="multipart/form-data")
    assert q.get_job(r.get_json()["job_id"])["meeting_language"] == "en"


def test_settings_save_meeting_and_notes_language(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch)
    flask_client.post("/settings/save", data=json.dumps({"language": "cs", "notes_language": "en"}),
                      content_type="application/json")
    saved = cfg.load()
    assert saved["language"] == "cs"
    assert saved["language_name"] == "Czech"
    assert saved["notes_language"] == "en"


def test_settings_save_rejects_bad_language_values(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, language="cs", notes_language="same")
    flask_client.post("/settings/save", data=json.dumps({"language": "xx", "notes_language": "auto"}),
                      content_type="application/json")
    saved = cfg.load()
    assert saved["language"] == "cs"
    assert saved["notes_language"] == "same"


def test_wizard_complete_saves_meeting_language(flask_client, tmp_path, monkeypatch):
    cfg = _use_tmp_config(tmp_path, monkeypatch, setup_complete=False, language="cs")
    flask_client.post("/wizard/complete", data=json.dumps({
        "generate_notes_default": False, "language": "en",
        "vault_path": str(tmp_path / "notes"),
    }), content_type="application/json")
    assert cfg.load()["language"] == "en"


def test_index_preselects_settings_meeting_language(flask_client, tmp_path, monkeypatch):
    _use_tmp_config(tmp_path, monkeypatch, language="en", ui_language="cs")
    html = flask_client.get("/").get_data(as_text=True)
    assert 'id="meeting-language"' in html
    assert '<option value="en" selected>Angličtina</option>' in html


def test_settings_save_new_ui_language_refreshes_tray_menu(flask_client, monkeypatch):
    import app.server as srv
    tray = MagicMock()
    monkeypatch.setattr(srv._recording_service, "_tray", tray)
    flask_client.post("/settings/save", data=json.dumps({"ui_language": "cs"}),
                      content_type="application/json")
    tray.refresh_menu.assert_called_once()

    tray.reset_mock()
    flask_client.post("/settings/save", data=json.dumps({"ui_language": "cs"}),
                      content_type="application/json")
    tray.refresh_menu.assert_not_called()  # unchanged language: no rebuild


def test_import_tooltip_follows_ui_language(flask_client, monkeypatch):
    import app.config as cfg
    import app.server as srv
    tray = MagicMock()
    monkeypatch.setattr(srv._recording_service, "_tray", tray)
    cfg.save({**cfg.DEFAULTS, "ui_language": "cs"})
    r = flask_client.post("/import-transcript", data=json.dumps({"transcript": "Ahoj"}),
                          content_type="application/json")
    assert r.status_code == 200
    tray.set_tooltip.assert_called_with("FuseMark — Zpracovávám import")
