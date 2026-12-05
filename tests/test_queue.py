import pytest
import app.queue as q


def test_conn_sets_busy_timeout(db_path):
    with q._conn() as con:
        assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_create_job_defaults(db_path):
    job_id = q.create_job(label="Test", folder="Other")
    job = q.get_job(job_id)
    assert job is not None
    assert job["status"] == "recording"
    assert job["label"] == "Test"
    assert job["folder"] == "Other"


def test_create_job_returns_uuid(db_path):
    job_id = q.create_job()
    assert len(job_id) == 36
    assert job_id.count("-") == 4


def test_set_status_valid(db_path):
    job_id = q.create_job()
    for status in ["queued", "transcribing", "generating", "done"]:
        q.set_status(job_id, status)
        assert q.get_job(job_id)["status"] == status


def test_set_status_invalid(db_path):
    job_id = q.create_job()
    with pytest.raises(ValueError, match="Invalid status"):
        q.set_status(job_id, "flying")


def test_delete_job_done(db_path):
    job_id = q.create_job()
    q.set_status(job_id, "queued")
    q.set_status(job_id, "done")
    q.delete_job(job_id)
    assert q.get_job(job_id) is None


def test_delete_job_error(db_path):
    job_id = q.create_job()
    q.set_status(job_id, "queued")
    q.set_status(job_id, "error")
    q.delete_job(job_id)
    assert q.get_job(job_id) is None


def test_delete_job_blocked_in_progress(db_path):
    job_id = q.create_job()
    q.set_status(job_id, "queued")
    q.delete_job(job_id)  # should be no-op
    assert q.get_job(job_id) is not None


def test_recover_interrupted(db_path):
    j1 = q.create_job(label="A")
    j2 = q.create_job(label="B")
    q.set_status(j1, "queued")
    q.set_status(j1, "transcribing")
    q.set_status(j2, "queued")
    q.set_status(j2, "generating")
    count = q.recover_interrupted_jobs()
    assert count == 2
    assert q.get_job(j1)["status"] == "queued"
    assert q.get_job(j2)["status"] == "queued"


def test_recover_skips_done_and_error(db_path):
    j_done = q.create_job(label="done")
    q.set_status(j_done, "queued")
    q.set_status(j_done, "done")
    j_err = q.create_job(label="error")
    q.set_status(j_err, "queued")
    q.set_status(j_err, "error")
    count = q.recover_interrupted_jobs()
    assert count == 0
    assert q.get_job(j_done)["status"] == "done"
    assert q.get_job(j_err)["status"] == "error"


def test_recover_marks_ghost_recording_jobs_as_error(db_path):
    j_rec = q.create_job(label="recording")
    count = q.recover_interrupted_jobs()
    assert count == 1
    job = q.get_job(j_rec)
    assert job["status"] == "error"
    assert job["error_message"] == "recording interrupted — no audio could be recovered"
    assert job["error_code"] == "recording_failed"


def test_clear_completed(db_path):
    j_done = q.create_job()
    q.set_status(j_done, "queued")
    q.set_status(j_done, "done")
    j_err = q.create_job()
    q.set_status(j_err, "queued")
    q.set_status(j_err, "error")
    j_active = q.create_job()
    q.set_status(j_active, "queued")
    q.clear_completed()
    assert q.get_job(j_done) is None
    assert q.get_job(j_err) is None
    assert q.get_job(j_active) is not None


def test_list_jobs_filter(db_path):
    j1 = q.create_job()
    j2 = q.create_job()
    q.set_status(j1, "queued")
    q.set_status(j2, "queued")
    q.set_status(j2, "done")
    queued = q.list_jobs(status="queued")
    assert len(queued) == 1
    assert queued[0]["id"] == j1


def test_update_job_arbitrary_fields(db_path):
    job_id = q.create_job()
    q.update_job(job_id, transcript="hello", extra_context="ctx")
    job = q.get_job(job_id)
    assert job["transcript"] == "hello"
    assert job["extra_context"] == "ctx"


def test_get_job_missing(db_path):
    assert q.get_job("nonexistent-id") is None


def test_meeting_date_field(db_path):
    job_id = q.create_job()
    q.update_job(job_id, meeting_date="2025-06-01", template="Meeting")
    job = q.get_job(job_id)
    assert job["meeting_date"] == "2025-06-01"
    assert job["template"] == "Meeting"


def test_init_db_creates_glossary_terms_column(db_path):
    import sqlite3
    with sqlite3.connect(db_path) as con:
        cols = {row[1] for row in con.execute("PRAGMA table_info(jobs)").fetchall()}
    assert "glossary_terms" in cols


def test_update_job_no_fields_is_noop(db_path):
    job_id = q.create_job()
    before = q.get_job(job_id)
    q.update_job(job_id)  # no fields — early return, updated_at unchanged
    after = q.get_job(job_id)
    assert before["updated_at"] == after["updated_at"]


# ------------------------------------------------------------------
# list_jobs() — has_transcript filter
# ------------------------------------------------------------------

def test_init_db_enables_wal_mode(db_path):
    import sqlite3
    with sqlite3.connect(db_path) as con:
        mode = con.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"


def test_list_jobs_has_transcript_true_returns_only_jobs_with_transcript(db_path):
    j_audio = q.create_job(label="audio")
    q.set_status(j_audio, "queued")
    j_import = q.create_job(label="imported")
    q.update_job(j_import, transcript="Hello world")
    q.set_status(j_import, "queued")

    result = q.list_jobs(status="queued", has_transcript=True)
    ids = [r["id"] for r in result]
    assert j_import in ids
    assert j_audio not in ids


def test_list_jobs_has_transcript_false_returns_only_jobs_without_transcript(db_path):
    j_audio = q.create_job(label="audio")
    q.set_status(j_audio, "queued")
    j_import = q.create_job(label="imported")
    q.update_job(j_import, transcript="Hello world")
    q.set_status(j_import, "queued")

    result = q.list_jobs(status="queued", has_transcript=False)
    ids = [r["id"] for r in result]
    assert j_audio in ids
    assert j_import not in ids


def test_list_jobs_has_transcript_none_returns_all(db_path):
    j_audio = q.create_job(label="audio")
    q.set_status(j_audio, "queued")
    j_import = q.create_job(label="imported")
    q.update_job(j_import, transcript="Hello world")
    q.set_status(j_import, "queued")

    result = q.list_jobs(status="queued", has_transcript=None)
    ids = [r["id"] for r in result]
    assert j_audio in ids
    assert j_import in ids


def test_list_jobs_has_transcript_true_without_status_filter(db_path):
    j_queued = q.create_job(label="imp-queued")
    q.update_job(j_queued, transcript="text")
    q.set_status(j_queued, "queued")
    j_done = q.create_job(label="imp-done")
    q.update_job(j_done, transcript="text")
    q.set_status(j_done, "queued")
    q.set_status(j_done, "done")
    j_audio = q.create_job(label="audio")
    q.set_status(j_audio, "queued")

    result = q.list_jobs(has_transcript=True)
    ids = [r["id"] for r in result]
    assert j_queued in ids
    assert j_done in ids
    assert j_audio not in ids


def test_list_jobs_has_transcript_false_treats_empty_string_as_no_transcript(db_path):
    j = q.create_job(label="empty")
    q.update_job(j, transcript="")
    q.set_status(j, "queued")

    result = q.list_jobs(status="queued", has_transcript=False)
    ids = [r["id"] for r in result]
    assert j in ids


def test_new_jobs_want_notes_by_default(db_path):
    """#82: the generate_notes column defaults to 1, so existing behaviour is kept."""
    job_id = q.create_job(label="x")
    assert q.get_job(job_id)["generate_notes"] == 1


def test_generate_notes_migration_backfills_existing_rows(tmp_path, monkeypatch):
    import sqlite3
    path = str(tmp_path / "old.db")
    monkeypatch.setattr(q, "DB_PATH", path)
    with sqlite3.connect(path) as con:   # a database from before #82
        con.execute(q.CREATE_TABLE)
        con.execute("INSERT INTO jobs (id, created_at, status, updated_at) VALUES ('old', 'x', 'done', 'x')")
    q.init_db()
    assert q.get_job("old")["generate_notes"] == 1


def test_new_jobs_have_no_meeting_language_override(db_path):
    job_id = q.create_job(label="x")
    assert q.get_job(job_id)["meeting_language"] is None


def test_tests_never_touch_the_real_data_dir():
    """Guard for conftest._isolate_user_data."""
    import os
    import app.config as cfg
    real = os.path.join(os.environ.get("APPDATA", ""), "FuseMark")
    real_models = os.path.join(os.environ.get("LOCALAPPDATA", ""), "FuseMark")
    for path in (q.DB_PATH, cfg.CONFIG_PATH, cfg.DATA_DIR):
        assert not os.path.normcase(path).startswith(os.path.normcase(real))
    assert not os.path.normcase(cfg.DEFAULTS["whisper_model_dir"]).startswith(os.path.normcase(real_models))


def test_tests_never_touch_the_real_keyring():
    """Guard for conftest._isolate_user_data's in-memory keyring."""
    import keyring
    keyring.set_password("FuseMark-Test", "api_key", "x")
    assert keyring.get_password("FuseMark-Test", "api_key") == "x"
    assert keyring.get_password("FuseMark-Anthropic", "api_key") is None
