from unittest.mock import MagicMock, patch
import pytest

from app.exceptions import ModelNotReadyError
from app.worker import Worker, _RetryableError


def _make_job(overrides=None):
    base = {
        "id": "test-job-id",
        "label": "Test Meeting",
        "folder": "Other",
        "template": None,
        "meeting_date": None,
        "transcript": None,
        "scratch_notes": None,
        "extra_context": None,
        "audio_path": "/tmp/audio.mp3",
        "recording_path": None,
        "created_at": "2026-01-01T10:00:00+00:00",
        "error_message": None,
        "retry_count": 0,
    }
    if overrides:
        base.update(overrides)
    return base


@pytest.fixture
def mocks():
    job = _make_job()
    job_with_transcript = _make_job({"transcript": "Hello world"})

    with (
        patch("app.worker.q") as mock_q,
        patch("app.worker.cfg") as mock_cfg,
        patch("app.worker.transcribe") as mock_transcribe,
        patch("app.worker.generate_notes") as mock_generate,
        patch("app.worker.save_note") as mock_save_note,
        patch("app.worker.save_transcript") as mock_save_transcript,
        patch("app.worker.suggest_glossary_terms") as mock_suggest,
    ):
        mock_cfg.load.return_value = {"vault_path": "/vault", "whisper_model": "small"}
        mock_q.list_jobs.return_value = [job]
        mock_q.get_job.return_value = job_with_transcript
        mock_transcribe.return_value = "Hello world"
        mock_generate.return_value = "# Note"
        mock_save_note.return_value = "/vault/note.md"
        mock_save_transcript.return_value = "/vault/transcript.md"
        mock_suggest.return_value = []

        yield {
            "q": mock_q,
            "cfg": mock_cfg,
            "transcribe": mock_transcribe,
            "generate": mock_generate,
            "save_note": mock_save_note,
            "save_transcript": mock_save_transcript,
            "suggest": mock_suggest,
            "job": job,
            "job_with_transcript": job_with_transcript,
        }


# ------------------------------------------------------------------
# Normal flow
# ------------------------------------------------------------------

def test_normal_flow(mocks):
    w = Worker()
    w._process_next()

    mocks["q"].set_status.assert_any_call("test-job-id", "transcribing")
    mocks["q"].set_status.assert_any_call("test-job-id", "generating")
    mocks["q"].set_status.assert_any_call("test-job-id", "done")
    mocks["transcribe"].assert_called_once()
    mocks["generate"].assert_called_once()
    mocks["save_note"].assert_called_once()
    mocks["save_transcript"].assert_called_once()


def test_normal_flow_refetches_job_after_transcription(mocks):
    w = Worker()
    w._process_next()
    mocks["q"].get_job.assert_called_with("test-job-id")


# ------------------------------------------------------------------
# Imported job (transcript pre-populated)
# ------------------------------------------------------------------

def test_imported_job_skips_transcription(mocks):
    imported_job = _make_job({"transcript": "Pre-existing transcript"})
    mocks["q"].list_jobs.return_value = [imported_job]
    mocks["q"].get_job.return_value = imported_job

    w = Worker()
    w._process_next()

    mocks["transcribe"].assert_not_called()
    mocks["generate"].assert_called_once()
    mocks["q"].set_status.assert_any_call("test-job-id", "done")


def test_imported_job_does_not_set_transcribing_status(mocks):
    imported_job = _make_job({"transcript": "Already transcribed"})
    mocks["q"].list_jobs.return_value = [imported_job]
    mocks["q"].get_job.return_value = imported_job

    w = Worker()
    w._process_next()

    called_statuses = [c.args[1] for c in mocks["q"].set_status.call_args_list]
    assert "transcribing" not in called_statuses


# ------------------------------------------------------------------
# Transcription error
# ------------------------------------------------------------------

def test_transcription_error_marks_job_error(mocks):
    mocks["transcribe"].side_effect = RuntimeError("audio corrupted")

    w = Worker()
    w._process_next()

    mocks["q"].update_job.assert_called_with(
        "test-job-id",
        status="error",
        error_message="Transcription failed: audio corrupted",
        error_code="transcription_failed",
    )
    mocks["generate"].assert_not_called()


@pytest.mark.parametrize("empty", ["", "   \n  ", None])
def test_empty_transcript_marks_error_without_llm_call(mocks, empty):
    """#93: a silent recording must not trigger a paid LLM call that invents
    a note — the job errors with a 'no speech' message and keeps its audio."""
    from app.worker import NO_SPEECH_MESSAGE
    mocks["transcribe"].return_value = empty or ""
    mocks["q"].get_job.return_value = _make_job({"transcript": empty})

    w = Worker()
    w._process_next()

    mocks["q"].update_job.assert_any_call(
        "test-job-id", status="error", error_message=NO_SPEECH_MESSAGE, error_code="no_speech",
    )
    mocks["generate"].assert_not_called()
    mocks["suggest"].assert_not_called()
    mocks["save_note"].assert_not_called()
    called_statuses = [c.args[1] for c in mocks["q"].set_status.call_args_list]
    assert "done" not in called_statuses


def test_model_not_ready_uses_clean_message(mocks):
    mocks["transcribe"].side_effect = ModelNotReadyError(
        "Whisper model not downloaded — go to Settings to download it."
    )

    w = Worker()
    w._process_next()

    mocks["q"].update_job.assert_called_with(
        "test-job-id",
        status="error",
        error_message="Whisper model not downloaded — go to Settings to download it.",
        error_code="model_missing",
    )
    mocks["generate"].assert_not_called()


# ------------------------------------------------------------------
# Retryable generation error
# ------------------------------------------------------------------

def test_retryable_error_increments_retry_count(mocks):
    mocks["generate"].side_effect = _RetryableError("rate limit")

    w = Worker()
    w._process_next()

    update_calls = mocks["q"].update_job.call_args_list
    # A re-queue (status back to "queued") must have happened, with retry_count=1
    # and a clean (unprefixed) error_message.
    assert any(
        c.kwargs.get("status") == "queued"
        and c.kwargs.get("retry_count") == 1
        and c.kwargs.get("error_message") == "rate limit"
        for c in update_calls
    )


def test_retryable_error_requeues_job(mocks):
    mocks["generate"].side_effect = _RetryableError("connection error")

    w = Worker()
    w._process_next()

    statuses = [
        c.kwargs.get("status") for c in mocks["q"].update_job.call_args_list
        if "status" in c.kwargs
    ]
    assert "queued" in statuses


def test_max_retries_marks_permanent_error(mocks):
    # Use pre-populated transcript so worker doesn't re-fetch job (which would reset error_message)
    job = _make_job({"transcript": "text", "retry_count": 5})
    mocks["q"].list_jobs.return_value = [job]
    mocks["generate"].side_effect = _RetryableError("still failing")

    w = Worker()
    w._process_next()

    update_calls = mocks["q"].update_job.call_args_list
    error_statuses = [c for c in update_calls if c.kwargs.get("status") == "error"]
    assert len(error_statuses) >= 1


# ------------------------------------------------------------------
# Meeting date threading
# ------------------------------------------------------------------

def test_meeting_date_threads_to_save_functions(mocks):
    job = _make_job({"transcript": "text", "meeting_date": "2025-06-01"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    w = Worker()
    w._process_next()

    _, save_transcript_kwargs = mocks["save_transcript"].call_args
    assert save_transcript_kwargs.get("date_str") == "2025-06-01"

    _, save_note_kwargs = mocks["save_note"].call_args
    assert save_note_kwargs.get("date_str") == "2025-06-01"


def test_meeting_date_passes_to_generate_notes(mocks):
    job = _make_job({"transcript": "text", "meeting_date": "2025-05-22"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    Worker()._process_next()

    _, generate_kwargs = mocks["generate"].call_args
    assert generate_kwargs.get("date_str") == "2025-05-22"


def _notes_language_for(mocks, job_fields, config):
    job = _make_job({"transcript": "text", **job_fields})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["cfg"].load.return_value = {"vault_path": "/vault", **config}
    Worker()._process_next()
    return mocks["generate"].call_args.kwargs.get("language")


def test_notes_language_same_as_meeting_by_default(mocks):
    # An old config (no notes_language) keeps writing in the meeting language.
    assert _notes_language_for(mocks, {}, {"language": "de", "language_name": "German"}) == "German"


def test_notes_language_setting_overrides_meeting_language(mocks):
    # #116: Czech meetings, English notes.
    assert _notes_language_for(mocks, {}, {"language": "cs", "notes_language": "en"}) == "English"


def test_notes_language_same_follows_per_meeting_language(mocks):
    assert _notes_language_for(mocks, {"meeting_language": "en"},
                               {"language": "cs", "notes_language": "same"}) == "English"


def test_notes_language_same_with_auto_detect_matches_transcript(mocks):
    assert _notes_language_for(mocks, {}, {"language": "auto", "notes_language": "same"}) == "Auto-detect"


def test_transcribe_receives_per_meeting_language(mocks):
    job = _make_job({"meeting_language": "en"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    Worker()._process_next()
    assert mocks["transcribe"].call_args.kwargs.get("language") == "en"


def test_transcribe_without_meeting_language_uses_settings(mocks):
    job = _make_job({})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    Worker()._process_next()
    assert mocks["transcribe"].call_args.kwargs.get("language") is None


def test_glossary_terms_stored_in_glossary_terms_column(mocks):
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["suggest"].return_value = [{"canonical": "JIRA", "type": "product", "aliases": [], "context": "Issue tracker"}]

    w = Worker()
    w._process_next()

    update_calls = mocks["q"].update_job.call_args_list
    glossary_calls = [c for c in update_calls if "glossary_terms" in c.kwargs]
    assert len(glossary_calls) == 1
    assert "error_message" not in glossary_calls[0].kwargs


def test_glossary_suggestion_skipped_when_disabled(mocks):
    """glossary_suggestions: False must skip the paid suggest_glossary_terms()
    call entirely, not just discard its result."""
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["cfg"].load.return_value = {"vault_path": "/vault", "whisper_model": "small", "glossary_suggestions": False}

    w = Worker()
    w._process_next()

    mocks["suggest"].assert_not_called()
    update_calls = mocks["q"].update_job.call_args_list
    assert not [c for c in update_calls if "glossary_terms" in c.kwargs]


def test_glossary_suggestion_runs_when_enabled_explicitly(mocks):
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["cfg"].load.return_value = {"vault_path": "/vault", "whisper_model": "small", "glossary_suggestions": True}
    mocks["suggest"].return_value = [{"canonical": "JIRA", "type": "product", "aliases": [], "context": ""}]

    w = Worker()
    w._process_next()

    mocks["suggest"].assert_called_once()


def test_llm_rate_limit_error_causes_retry(mocks):
    from app.exceptions import LLMRateLimitError

    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["generate"].side_effect = LLMRateLimitError("rate limit hit")

    w = Worker()
    w._process_next()

    statuses = [c.kwargs.get("status") for c in mocks["q"].update_job.call_args_list if "status" in c.kwargs]
    assert "queued" in statuses


def test_llm_transient_error_causes_retry(mocks):
    from app.exceptions import LLMTransientError

    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["generate"].side_effect = LLMTransientError("connection reset")

    w = Worker()
    w._process_next()

    statuses = [c.kwargs.get("status") for c in mocks["q"].update_job.call_args_list if "status" in c.kwargs]
    assert "queued" in statuses


# ------------------------------------------------------------------
# Retry classification + backoff (#91)
# ------------------------------------------------------------------

def test_llm_request_error_fails_immediately_without_retry(mocks):
    """A permanent rejection (400/404/...) can't succeed on retry."""
    from app.exceptions import LLMRequestError

    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["generate"].side_effect = LLMRequestError("Anthropic could not find the AI model")

    Worker()._process_next()

    calls = mocks["q"].update_job.call_args_list
    assert not any(c.kwargs.get("status") == "queued" for c in calls)
    assert any(c.kwargs.get("status") == "error"
               and "could not find the AI model" in c.kwargs.get("error_message", "")
               for c in calls)


@pytest.mark.parametrize("retries_so_far,expected_delay", [(0, 30), (1, 120), (2, 300), (3, 900), (4, 1800)])
def test_retry_schedules_growing_delay(mocks, monkeypatch, retries_so_far, expected_delay):
    from datetime import datetime, timezone
    import app.worker as worker_mod

    fixed_now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(worker_mod, "_now", lambda: fixed_now)
    job = _make_job({"transcript": "text", "retry_count": retries_so_far})
    mocks["q"].list_jobs.return_value = [job]
    mocks["generate"].side_effect = _RetryableError("overloaded")

    Worker()._process_next()

    requeue = next(c for c in mocks["q"].update_job.call_args_list if c.kwargs.get("status") == "queued")
    due = datetime.fromisoformat(requeue.kwargs["next_attempt_at"])
    assert (due - fixed_now).total_seconds() == expected_delay


def test_retry_delays_cover_every_retry():
    from app.worker import MAX_RETRIES, RETRY_DELAYS
    assert len(RETRY_DELAYS) == MAX_RETRIES
    assert list(RETRY_DELAYS) == sorted(RETRY_DELAYS)


def test_job_waiting_for_retry_is_skipped(mocks):
    """A job inside its backoff window must not be picked up — and must not
    block other queued jobs."""
    from datetime import datetime, timedelta, timezone
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    waiting = _make_job({"id": "waiting", "transcript": "t", "retry_count": 1,
                         "next_attempt_at": future, "created_at": "2026-01-01T09:00:00+00:00"})
    fresh = _make_job({"id": "fresh", "transcript": "t", "created_at": "2026-01-01T10:00:00+00:00"})
    mocks["q"].list_jobs.return_value = [waiting, fresh]
    mocks["q"].get_job.return_value = fresh

    Worker()._process_next(audio_track=False)

    processed = {c.args[0] for c in mocks["q"].set_status.call_args_list}
    assert processed == {"fresh"}


def test_job_past_its_retry_time_is_picked_up(mocks):
    from datetime import datetime, timedelta, timezone
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    job = _make_job({"transcript": "t", "retry_count": 2, "next_attempt_at": past})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    Worker()._process_next(audio_track=False)

    mocks["generate"].assert_called_once()


def test_manual_retry_runs_immediately_despite_old_next_attempt_at():
    """/jobs/<id>/retry resets retry_count to 0 — a stale next_attempt_at from
    the automatic retries must not delay the user's explicit Retry."""
    from datetime import datetime, timedelta, timezone
    from app.worker import _is_due
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert _is_due({"retry_count": 0, "next_attempt_at": future}) is True


def test_unreadable_next_attempt_at_never_blocks_a_job():
    from app.worker import _is_due
    assert _is_due({"retry_count": 2, "next_attempt_at": "garbage"}) is True


# ------------------------------------------------------------------
# Custom note template (vault-stored) threading
# ------------------------------------------------------------------

def test_custom_template_loaded_and_passed_to_generate_notes(mocks):
    job = _make_job({"transcript": "text", "template": "Standup"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    with patch("app.worker.load_template", return_value="## Agenda\n## Decisions") as mock_load:
        w = Worker()
        w._process_next()

    mock_load.assert_called_once_with("/vault", "Standup")
    _, generate_kwargs = mocks["generate"].call_args
    assert generate_kwargs.get("custom_template") == "## Agenda\n## Decisions"


def test_template_instruction_block_passed_and_stripped_from_custom_template(mocks):
    job = _make_job({"transcript": "text", "template": "SalesCall"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    raw_template = "## Agenda\n<!-- fusemark:prompt\nBe terse.\n-->\n## Decisions"
    with patch("app.worker.load_template", return_value=raw_template):
        w = Worker()
        w._process_next()

    _, generate_kwargs = mocks["generate"].call_args
    assert generate_kwargs.get("template_instructions") == "Be terse."
    assert "fusemark:prompt" not in generate_kwargs.get("custom_template")
    assert "## Agenda" in generate_kwargs.get("custom_template")


def test_template_without_block_passes_empty_instructions(mocks):
    job = _make_job({"transcript": "text", "template": "Standup"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    with patch("app.worker.load_template", return_value="## Agenda\n## Decisions"):
        w = Worker()
        w._process_next()

    _, generate_kwargs = mocks["generate"].call_args
    assert generate_kwargs.get("template_instructions") == ""


def test_no_template_selected_passes_empty_custom_template(mocks):
    job = _make_job({"transcript": "text", "template": None})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    w = Worker()
    w._process_next()

    _, generate_kwargs = mocks["generate"].call_args
    assert generate_kwargs.get("custom_template") == ""


def test_template_not_found_in_vault_passes_empty_custom_template(mocks):
    job = _make_job({"transcript": "text", "template": "Nonexistent"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    with patch("app.worker.load_template", return_value=None):
        w = Worker()
        w._process_next()

    _, generate_kwargs = mocks["generate"].call_args
    assert generate_kwargs.get("custom_template") == ""


# ------------------------------------------------------------------
# Empty queue
# ------------------------------------------------------------------

def test_empty_queue_does_nothing(mocks):
    mocks["q"].list_jobs.return_value = []

    w = Worker()
    w._process_next()

    mocks["transcribe"].assert_not_called()
    mocks["generate"].assert_not_called()
    mocks["q"].set_status.assert_not_called()


# ------------------------------------------------------------------
# Tray callbacks
# ------------------------------------------------------------------

def test_on_tooltip_called_after_done(mocks):
    tooltip = MagicMock()
    w = Worker()
    w.on_tooltip = tooltip
    w._process_next()
    tooltip.assert_called_with("FuseMark")


def test_on_tooltip_called_on_model_not_ready(mocks):
    from app.exceptions import ModelNotReadyError
    mocks["transcribe"].side_effect = ModelNotReadyError("model missing")
    tooltip = MagicMock()
    w = Worker()
    w.on_tooltip = tooltip
    w._process_next()
    tooltip.assert_called_with("FuseMark")


def test_on_tooltip_called_on_transcription_error(mocks):
    mocks["transcribe"].side_effect = RuntimeError("audio corrupted")
    tooltip = MagicMock()
    w = Worker()
    w.on_tooltip = tooltip
    w._process_next()
    tooltip.assert_called_with("FuseMark")


def test_on_transcribing_callbacks_fired(mocks):
    on_transcribing = MagicMock()
    w = Worker()
    w.on_transcribing = on_transcribing
    w._process_next()
    on_transcribing.assert_any_call(True)
    on_transcribing.assert_any_call(False)


def test_on_transcribing_false_called_even_on_error(mocks):
    mocks["transcribe"].side_effect = RuntimeError("crash")
    on_transcribing = MagicMock()
    w = Worker()
    w.on_transcribing = on_transcribing
    w._process_next()
    on_transcribing.assert_any_call(False)


# ------------------------------------------------------------------
# Generation non-retryable exception
# ------------------------------------------------------------------

def test_generate_non_retryable_exception_marks_error(mocks):
    mocks["generate"].side_effect = RuntimeError("unexpected failure")
    w = Worker()
    w._process_next()
    update_calls = mocks["q"].update_job.call_args_list
    error_calls = [c for c in update_calls if c.kwargs.get("status") == "error"]
    assert len(error_calls) >= 1
    assert any("Generation failed" in str(c.kwargs.get("error_message", ""))
               for c in error_calls)


# ------------------------------------------------------------------
# vault_path not set
# ------------------------------------------------------------------

def test_vault_path_not_set_causes_retry(mocks):
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["cfg"].load.return_value = {"vault_path": "", "language_name": "Czech"}

    w = Worker()
    w._process_next()

    statuses = [c.kwargs.get("status") for c in mocks["q"].update_job.call_args_list
                if "status" in c.kwargs]
    assert "queued" in statuses


# ------------------------------------------------------------------
# Job with no audio path
# ------------------------------------------------------------------

def test_no_audio_path_marks_job_error(mocks):
    job = _make_job({"audio_path": None, "recording_path": None})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = _make_job({"transcript": "result"})

    w = Worker()
    w._process_next()

    update_calls = mocks["q"].update_job.call_args_list
    error_calls = [c for c in update_calls if c.kwargs.get("status") == "error"]
    assert len(error_calls) >= 1


# ------------------------------------------------------------------
# Glossary suggestion non-fatal
# ------------------------------------------------------------------

def test_glossary_suggestion_error_is_nonfatal(mocks):
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["suggest"].side_effect = RuntimeError("api down")

    w = Worker()
    w._process_next()

    mocks["q"].set_status.assert_any_call("test-job-id", "done")


# ------------------------------------------------------------------
# P8 — Recordings housekeeping
# ------------------------------------------------------------------

def test_auto_delete_removes_file_when_enabled(mocks, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"audio")
    job = _make_job({"transcript": "text", "keep_audio": None, "audio_path": str(audio)})
    done_job = {**job}
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.side_effect = [
        {**job, "transcript": "Hello world"},  # re-fetch after transcription
        done_job,                               # re-fetch in _maybe_delete_recording
    ]
    mocks["cfg"].load.return_value = {
        "vault_path": "/vault",
        "language_name": "Czech",
        "auto_delete_recordings": True,
        "max_recordings_gb": 0,
    }

    w = Worker()
    w._process_next()

    assert not audio.exists()
    update_calls = mocks["q"].update_job.call_args_list
    assert any(c.kwargs.get("audio_path") is None for c in update_calls)


def test_auto_delete_skips_when_keep_audio_set(mocks, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"audio")
    job = _make_job({"transcript": "text", "keep_audio": 1, "audio_path": str(audio)})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["cfg"].load.return_value = {
        "vault_path": "/vault",
        "language_name": "Czech",
        "auto_delete_recordings": True,
        "max_recordings_gb": 0,
    }

    w = Worker()
    w._process_next()

    assert audio.exists()


def test_auto_delete_skips_when_flag_off(mocks, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"audio")
    job = _make_job({"transcript": "text", "keep_audio": None, "audio_path": str(audio)})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["cfg"].load.return_value = {
        "vault_path": "/vault",
        "language_name": "Czech",
        "auto_delete_recordings": False,
        "max_recordings_gb": 0,
    }

    w = Worker()
    w._process_next()

    assert audio.exists()


def test_auto_delete_missing_file_no_crash(mocks):
    job = _make_job({"transcript": "text", "keep_audio": None, "audio_path": "/nonexistent/rec.mp3"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job
    mocks["cfg"].load.return_value = {
        "vault_path": "/vault",
        "language_name": "Czech",
        "auto_delete_recordings": True,
        "max_recordings_gb": 0,
    }

    w = Worker()
    w._process_next()  # should not raise

    mocks["q"].set_status.assert_any_call("test-job-id", "done")


def test_enforce_size_limit_deletes_oldest(monkeypatch, tmp_path):
    from app.worker import _enforce_size_limit
    import app.queue as q_real
    import app.config as cfg_real

    rdir = tmp_path / "recordings"
    rdir.mkdir()
    old_mp3 = rdir / "old.mp3"
    new_mp3 = rdir / "new.mp3"
    old_mp3.write_bytes(b"x" * 1024)
    new_mp3.write_bytes(b"x" * 1024)

    monkeypatch.setattr(q_real, "DB_PATH", str(tmp_path / "jobs.db"))
    q_real.init_db()
    monkeypatch.setattr(cfg_real, "DATA_DIR", str(tmp_path))

    j1 = q_real.create_job(label="old")
    q_real.update_job(j1, audio_path=str(old_mp3))
    q_real.update_job(j1, status="done", created_at="2026-01-01T10:00:00+00:00")

    j2 = q_real.create_job(label="new")
    q_real.update_job(j2, audio_path=str(new_mp3))
    q_real.update_job(j2, status="done", created_at="2026-01-02T10:00:00+00:00")

    # Limit smaller than total (2 KB), so oldest should be deleted
    _enforce_size_limit({"max_recordings_gb": 1 / (1024 ** 2), "auto_delete_recordings": False})

    assert not old_mp3.exists()
    assert new_mp3.exists()


# ------------------------------------------------------------------
# Worker thread lifecycle — start() / stop() / _loop()
# ------------------------------------------------------------------

def test_worker_start_creates_running_thread():
    w = Worker()
    with patch('app.worker.POLL_INTERVAL', 0), \
         patch.object(w, '_process_next'):
        w.start()
        assert w._thread is not None
        assert w._thread.is_alive()
        w.stop()


def test_worker_stop_terminates_thread():
    w = Worker()
    with patch('app.worker.POLL_INTERVAL', 0), \
         patch.object(w, '_process_next'):
        w.start()
        w.stop()
        assert not w._thread.is_alive()


def test_loop_swallows_process_next_exception_and_continues():
    """_loop() must catch any exception from _process_next() and keep running."""
    calls = []

    w = Worker()

    def fake_process_next():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("unexpected crash")
        w._stop_event.set()  # exit after second successful call

    with patch('app.worker.POLL_INTERVAL', 0), \
         patch.object(w, '_process_next', side_effect=fake_process_next):
        w._loop()

    assert len(calls) == 2


# ------------------------------------------------------------------
# P8 — OSError swallowing in auto-delete paths
# ------------------------------------------------------------------

def test_auto_delete_oserror_is_swallowed(mocks, tmp_path):
    """An OSError during file removal must not propagate out of _process_next()."""
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"audio")
    job = _make_job({"transcript": "text", "keep_audio": None, "audio_path": str(audio)})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.side_effect = [
        {**job, "transcript": "text"},
        job,
    ]
    mocks["cfg"].load.return_value = {
        "vault_path": "/vault",
        "language_name": "Czech",
        "auto_delete_recordings": True,
        "max_recordings_gb": 0,
    }

    with patch("app.worker.os.remove", side_effect=OSError("file locked")):
        w = Worker()
        w._process_next()  # must not raise

    mocks["q"].set_status.assert_any_call("test-job-id", "done")


def test_enforce_size_limit_oserror_is_swallowed(monkeypatch, tmp_path):
    """An OSError during deletion in _enforce_size_limit() must not propagate."""
    from app.worker import _enforce_size_limit
    import app.queue as q_real
    import app.config as cfg_real

    rdir = tmp_path / "recordings"
    rdir.mkdir()
    mp3 = rdir / "file.mp3"
    mp3.write_bytes(b"x" * 2048)

    monkeypatch.setattr(q_real, "DB_PATH", str(tmp_path / "jobs.db"))
    q_real.init_db()
    monkeypatch.setattr(cfg_real, "DATA_DIR", str(tmp_path))

    j = q_real.create_job(label="test")
    q_real.update_job(j, audio_path=str(mp3))
    q_real.update_job(j, status="done")

    with patch("app.worker.os.remove", side_effect=OSError("access denied")):
        _enforce_size_limit({"max_recordings_gb": 1 / (1024 ** 3)})  # limit of ~1 byte

    assert mp3.exists()  # file untouched because deletion was blocked


# ------------------------------------------------------------------
# Config injection
# ------------------------------------------------------------------

def test_worker_default_config_loader_uses_cfg_load():
    import app.config as real_cfg
    w = Worker()
    assert w._config_loader is real_cfg.load


def test_worker_injected_config_vault_path_empty_causes_retry(mocks):
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = job

    w = Worker(config_loader=lambda: {"vault_path": "", "language_name": "Czech",
                                       "auto_delete_recordings": False, "max_recordings_gb": 0})
    w._process_next()

    statuses = [c.kwargs.get("status") for c in mocks["q"].update_job.call_args_list
                if "status" in c.kwargs]
    assert "queued" in statuses


def test_worker_injected_config_auto_delete_removes_file(mocks, tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"audio")
    job = _make_job({"transcript": "text", "keep_audio": None, "audio_path": str(audio)})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.side_effect = [
        {**job, "transcript": "Hello world"},
        {**job},
    ]

    w = Worker(config_loader=lambda: {"vault_path": "/vault", "language_name": "Czech",
                                       "auto_delete_recordings": True, "max_recordings_gb": 0})
    w._process_next()

    assert not audio.exists()


# ------------------------------------------------------------------
# Two-track parallel processing (P10)
# ------------------------------------------------------------------

def test_audio_track_calls_list_jobs_without_transcript(mocks):
    mocks["q"].list_jobs.return_value = []
    w = Worker()
    w._process_next()
    mocks["q"].list_jobs.assert_called_once_with(status="queued", has_transcript=False)


def test_import_track_calls_list_jobs_with_transcript(mocks):
    mocks["q"].list_jobs.return_value = []
    w = Worker()
    w._process_next(audio_track=False)
    mocks["q"].list_jobs.assert_called_once_with(status="queued", has_transcript=True)


def test_import_track_calls_generate_but_not_transcribe(mocks):
    imported_job = _make_job({"transcript": "Pre-existing transcript"})
    mocks["q"].list_jobs.return_value = [imported_job]
    mocks["q"].get_job.return_value = imported_job

    w = Worker()
    w._process_next(audio_track=False)

    mocks["transcribe"].assert_not_called()
    mocks["generate"].assert_called_once()
    mocks["q"].set_status.assert_any_call("test-job-id", "done")


def test_start_creates_exactly_two_threads():
    w = Worker()
    with patch('app.worker.POLL_INTERVAL', 0), \
         patch.object(w, '_process_next'):
        w.start()
        assert w._audio_thread is not None
        assert w._import_thread is not None
        assert w._audio_thread.is_alive()
        assert w._import_thread.is_alive()
        assert w._audio_thread is not w._import_thread
        w.stop()


def test_stop_joins_both_threads():
    w = Worker()
    with patch('app.worker.POLL_INTERVAL', 0), \
         patch.object(w, '_process_next'):
        w.start()
        w.stop()
        assert not w._audio_thread.is_alive()
        assert not w._import_thread.is_alive()


def test_thread_backward_compat_alias():
    w = Worker()
    with patch('app.worker.POLL_INTERVAL', 0), \
         patch.object(w, '_process_next'):
        w.start()
        assert w._thread is w._audio_thread
        w.stop()


def test_import_loop_swallows_exception_and_continues():
    calls = []
    w = Worker()

    def fake_process_next(audio_track=True):
        calls.append(audio_track)
        if len(calls) == 1:
            raise RuntimeError("crash")
        w._stop_event.set()

    with patch('app.worker.POLL_INTERVAL', 0), \
         patch.object(w, '_process_next', side_effect=fake_process_next):
        w._import_loop()

    assert len(calls) == 2
    assert all(t is False for t in calls)


# ------------------------------------------------------------------
# error_code on every failure path (#45)
# ------------------------------------------------------------------

def _error_codes(mocks):
    return [c.kwargs.get("error_code") for c in mocks["q"].update_job.call_args_list
            if c.kwargs.get("status") in ("error", "queued")]


def test_model_not_ready_sets_model_missing_code(mocks):
    mocks["transcribe"].side_effect = ModelNotReadyError("not downloaded")
    Worker()._process_next()
    assert _error_codes(mocks) == ["model_missing"]


def test_transcription_failure_sets_code(mocks):
    mocks["transcribe"].side_effect = RuntimeError("decoder blew up")
    Worker()._process_next()
    assert _error_codes(mocks) == ["transcription_failed"]


@pytest.mark.parametrize("exc_name,code", [
    ("LLMAuthError", "api_key"),
    ("LLMRequestError", "llm_request"),
    ("LLMTruncatedError", "llm_truncated"),
])
def test_permanent_generation_failure_sets_code(mocks, exc_name, code):
    import app.exceptions as ex
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["generate"].side_effect = getattr(ex, exc_name)("nope")
    Worker()._process_next()
    assert _error_codes(mocks) == [code]


def test_retry_and_final_failure_carry_llm_unavailable(mocks):
    from app.exceptions import LLMTransientError
    from app.worker import MAX_RETRIES
    for retries in (0, MAX_RETRIES):
        mocks["q"].update_job.reset_mock()
        job = _make_job({"transcript": "text", "retry_count": retries})
        mocks["q"].list_jobs.return_value = [job]
        mocks["generate"].side_effect = LLMTransientError("overloaded")
        Worker()._process_next()
        assert _error_codes(mocks) == ["llm_unavailable"]


def test_missing_vault_carries_vault_missing_code(mocks):
    job = _make_job({"transcript": "text"})
    mocks["q"].list_jobs.return_value = [job]
    w = Worker(config_loader=lambda: {"vault_path": ""})
    w._process_next()
    assert _error_codes(mocks) == ["vault_missing"]


# ------------------------------------------------------------------
# Transcript-only jobs (#82)
# ------------------------------------------------------------------

def test_transcript_only_job_saves_transcript_without_any_llm_call(mocks):
    job = _make_job({"generate_notes": 0, "scratch_notes": "ask Petr about SAP"})
    mocks["q"].list_jobs.return_value = [job]
    mocks["q"].get_job.return_value = _make_job(
        {"generate_notes": 0, "transcript": "Hello world", "scratch_notes": "ask Petr about SAP"})

    Worker()._process_next()

    mocks["generate"].assert_not_called()
    mocks["suggest"].assert_not_called()   # glossary suggestions are an LLM call too
    mocks["save_note"].assert_not_called()
    mocks["save_transcript"].assert_called_once()
    assert mocks["save_transcript"].call_args.kwargs["scratch_notes"] == "ask Petr about SAP"
    mocks["q"].update_job.assert_any_call("test-job-id", transcript_path="/vault/transcript.md")
    mocks["q"].set_status.assert_any_call("test-job-id", "done")


def test_imported_transcript_only_job_also_skips_the_llm(mocks):
    job = _make_job({"generate_notes": 0, "transcript": "already here"})
    mocks["q"].list_jobs.return_value = [job]
    Worker()._process_next(audio_track=False)
    mocks["generate"].assert_not_called()
    mocks["q"].set_status.assert_any_call("test-job-id", "done")


@pytest.mark.parametrize("flag", [1, None])
def test_notes_job_still_generates(mocks, flag):
    """1 = notes wanted; None = a row from before the column existed."""
    job = _make_job({"generate_notes": flag, "transcript": "t"})
    mocks["q"].list_jobs.return_value = [job]
    Worker()._process_next(audio_track=False)
    mocks["generate"].assert_called_once()


def test_transcript_only_without_vault_waits_and_retries(mocks):
    job = _make_job({"generate_notes": 0, "transcript": "t"})
    mocks["q"].list_jobs.return_value = [job]
    Worker(config_loader=lambda: {"vault_path": ""})._process_next(audio_track=False)
    requeue = [c for c in mocks["q"].update_job.call_args_list if c.kwargs.get("status") == "queued"]
    assert requeue and requeue[0].kwargs["error_code"] == "vault_missing"
    mocks["save_transcript"].assert_not_called()


def test_scratch_notes_heading_follows_ui_language(mocks):
    job = _make_job({"generate_notes": 0, "transcript": "t", "scratch_notes": "x"})
    mocks["q"].list_jobs.return_value = [job]
    Worker(config_loader=lambda: {"vault_path": "/vault", "ui_language": "cs"})._process_next(audio_track=False)
    assert mocks["save_transcript"].call_args.kwargs["notes_heading"] == "Moje poznámky"


# ------------------------------------------------------------------
# Interface language for tooltips and unnamed meetings (#130)
# ------------------------------------------------------------------

def test_tooltips_follow_ui_language(mocks):
    mocks["cfg"].load.return_value = {"vault_path": "/vault", "ui_language": "cs"}
    tooltip = MagicMock()
    w = Worker()
    w.on_tooltip = tooltip
    w._process_next()
    texts = [c.args[0] for c in tooltip.call_args_list]
    assert "FuseMark — Přepisuji: Test Meeting" in texts
    assert "FuseMark — Generuji poznámky: Test Meeting" in texts


def test_tooltips_default_to_english(mocks):
    tooltip = MagicMock()
    w = Worker()
    w.on_tooltip = tooltip
    w._process_next()
    texts = [c.args[0] for c in tooltip.call_args_list]
    assert "FuseMark — Transcribing: Test Meeting" in texts


@pytest.mark.parametrize("ui_language, name", [("en", "Meeting"), ("cs", "Porada")])
def test_unnamed_meeting_files_use_localized_default_name(mocks, ui_language, name):
    mocks["cfg"].load.return_value = {"vault_path": "/vault", "ui_language": ui_language}
    unnamed = _make_job({"label": "", "transcript": "Hello world"})
    mocks["q"].list_jobs.return_value = [_make_job({"label": ""})]
    mocks["q"].get_job.return_value = unnamed
    Worker()._process_next()
    assert mocks["save_note"].call_args.args[1] == name
    assert mocks["save_transcript"].call_args.args[1] == name
