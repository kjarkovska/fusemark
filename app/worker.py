"""
worker.py — Background job processor for FuseMark

  queued -> transcribing -> generating -> done

Error strategy:
  - Transcription error   → job marked 'error', audio preserved (needs human review)
  - Temporary LLM error   → job reset to 'queued' and retried with growing delays
    (rate limit, overload, 5xx, network)   (RETRY_DELAYS: 30 s … 30 min, ~52 min in total)
  - Permanent LLM error   → job marked 'error' at once (bad key, 400/404, truncated note)
  - vault_path not set    → retried on the same schedule, so setting the vault in
                            Settings within the hour lets the job finish
"""

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

from app import error_codes
from app import queue as q
from app import config as cfg
from app.config import notes_language_name
from app.i18n import get_strings
from app.exceptions import ModelNotReadyError, LLMRateLimitError, LLMTransientError
from app.transcription import transcribe
from app.llm import generate_notes, suggest_glossary_terms
from app.notes import save_note, save_transcript, load_template, split_template_prompt


POLL_INTERVAL = 5   # seconds between queue checks
MAX_RETRIES = 5     # max retries for generation errors before marking as error

NO_SPEECH_MESSAGE = (
    "No speech detected in the recording — check that the right microphone "
    "and output device are selected in Settings. The audio was kept."
)


class Worker:
    def __init__(self, config_loader=None):
        self._config_loader = config_loader if config_loader is not None else cfg.load
        self._thread = None          # backward-compat alias → _audio_thread
        self._audio_thread = None
        self._import_thread = None
        self._stop_event = threading.Event()
        self.on_transcribing = None  # optional callback(bool) — wired to tray in main.py
        self.on_tooltip = None       # optional callback(str) — wired to tray.set_tooltip in main.py

    def start(self):
        self._stop_event.clear()
        self._audio_thread = threading.Thread(target=self._loop, daemon=True, name="worker-audio")
        self._import_thread = threading.Thread(target=self._import_loop, daemon=True, name="worker-import")
        self._thread = self._audio_thread  # backward-compat alias
        self._audio_thread.start()
        self._import_thread.start()
        logger.info("Started (audio + import tracks)")

    def stop(self):
        self._stop_event.set()
        if self._audio_thread:
            self._audio_thread.join(timeout=10)
        if self._import_thread:
            self._import_thread.join(timeout=10)
        logger.info("Stopped")

    def _loop(self):
        self._audio_loop()

    def _audio_loop(self):
        while not self._stop_event.is_set():
            try:
                self._process_next()
            except Exception as exc:
                logger.error("Unexpected error in audio loop: %s", exc)
            self._stop_event.wait(POLL_INTERVAL)

    def _import_loop(self):
        while not self._stop_event.is_set():
            try:
                self._process_next(audio_track=False)
            except Exception as exc:
                logger.error("Unexpected error in import loop: %s", exc)
            self._stop_event.wait(POLL_INTERVAL)

    def _process_next(self, audio_track: bool = True):
        jobs = q.list_jobs(status="queued", has_transcript=not audio_track)
        # A job waiting out a retry delay is skipped, so it neither hammers a
        # struggling provider nor blocks the jobs queued behind it (#91).
        jobs = [j for j in jobs if _is_due(j)]
        if not jobs:
            return

        job = sorted(jobs, key=lambda j: j["created_at"])[0]
        job_id = job["id"]
        logger.info("Processing job %s — '%s'", job_id, job.get('label', ''))

        if not job.get("transcript"):
            # Normal flow — transcribe from audio
            try:
                self._transcribe(job_id, job)
            except ModelNotReadyError as exc:
                q.update_job(job_id, status="error", error_message=str(exc),
                             error_code=error_codes.MODEL_MISSING)
                logger.error("Job %s model not ready: %s", job_id, exc)
                if self.on_tooltip:
                    self.on_tooltip("FuseMark")
                return
            except Exception as exc:
                q.update_job(job_id, status="error", error_message=f"Transcription failed: {exc}",
                             error_code=error_codes.TRANSCRIPTION_FAILED)
                logger.error("Job %s transcription error: %s", job_id, exc)
                if self.on_tooltip:
                    self.on_tooltip("FuseMark")
                return
            job = q.get_job(job_id)  # re-fetch to pick up transcript

            # A silent recording (dead/muted mic, wrong device) transcribes to
            # nothing. Don't pay for an LLM call that would invent a note from
            # the label alone (#93) — stop here and keep the audio.
            if not (job.get("transcript") or "").strip():
                q.update_job(job_id, status="error", error_message=NO_SPEECH_MESSAGE,
                             error_code=error_codes.NO_SPEECH)
                logger.warning("Job %s: no speech detected — skipping note generation", job_id)
                if self.on_tooltip:
                    self.on_tooltip("FuseMark")
                return
        # else: transcript pre-populated (imported) — skip directly to generation

        # Transcript-only jobs (#82) stop here: save the transcript, no LLM call
        # (not even glossary suggestions). generate_notes is NULL only for rows
        # written before the column existed — treat those as "notes wanted".
        wants_notes = job.get("generate_notes", 1) != 0
        step = self._generate if wants_notes else self._save_transcript_only

        # Generation errors → retry up to MAX_RETRIES, then error
        try:
            step(job_id, job)
        except _RetryableError as exc:
            retries = job.get("retry_count", 0) or 0
            if retries < MAX_RETRIES:
                delay = _retry_delay(retries)
                q.update_job(
                    job_id,
                    status="queued",
                    retry_count=retries + 1,
                    next_attempt_at=(_now() + timedelta(seconds=delay)).isoformat(),
                    error_message=str(exc),
                    error_code=exc.error_code,
                )
                logger.warning("Job %s will retry in %ss (%s/%s): %s",
                               job_id, delay, retries + 1, MAX_RETRIES, exc)
            else:
                q.update_job(job_id, status="error",
                             error_message=f"Generation failed after {MAX_RETRIES} retries: {exc}",
                             error_code=exc.error_code)
                logger.error("Job %s exceeded max retries: %s", job_id, exc)
            if self.on_tooltip:
                self.on_tooltip("FuseMark")
            return
        except Exception as exc:
            q.update_job(job_id, status="error", error_message=f"Generation failed: {exc}",
                         error_code=error_codes.for_exception(exc))
            logger.error("Job %s generation error: %s", job_id, exc)
            if self.on_tooltip:
                self.on_tooltip("FuseMark")
            return

        q.set_status(job_id, "done")
        self._maybe_delete_recording(job_id)
        logger.info("Job %s done", job_id)
        if self.on_tooltip:
            self.on_tooltip("FuseMark")

    def _strings(self):
        """UI strings in the configured interface language (#130)."""
        return get_strings(self._config_loader().get("ui_language", "en"))

    def _label(self, job):
        """The meeting name, or the localized default for an unnamed one."""
        return job.get("label") or self._strings()["default_meeting_name"]

    def _transcribe(self, job_id, job):
        q.set_status(job_id, "transcribing")
        if self.on_transcribing:
            self.on_transcribing(True)
        if self.on_tooltip:
            self.on_tooltip(self._strings()["tray_tooltip_transcribing"].format(label=self._label(job)))
        try:
            audio_path = job.get("audio_path") or job.get("recording_path")
            if not audio_path:
                raise ValueError("Job has no audio_path to transcribe.")
            transcript = transcribe(audio_path, job_id=job_id,
                                    language=job.get("meeting_language") or None)
            q.update_job(job_id, transcript=transcript)
        finally:
            if self.on_transcribing:
                self.on_transcribing(False)

    def _generate(self, job_id, job):
        q.set_status(job_id, "generating")
        if self.on_tooltip:
            self.on_tooltip(self._strings()["tray_tooltip_generating"].format(label=self._label(job)))
        config = self._config_loader()
        vault_path = config.get("vault_path", "")
        if not vault_path:
            raise _RetryableError("vault_path not set — configure it in Settings",
                                  error_code=error_codes.VAULT_MISSING)

        transcript = job.get("transcript") or ""
        date_str = job.get("meeting_date", "") or ""
        raw_template = load_template(vault_path, job.get("template", "") or "") or ""
        custom_template, template_instructions = split_template_prompt(raw_template)

        self._save_job_transcript(job_id, job, vault_path, config)

        try:
            note = generate_notes(
                transcript=transcript,
                label=job.get("label", ""),
                folder=job.get("folder", "Other"),
                scratch_notes=job.get("scratch_notes", "") or "",
                extra_context=job.get("extra_context", "") or "",
                language=notes_language_name(
                    job.get("meeting_language") or config.get("language", "cs"),
                    config.get("notes_language", "same")),
                date_str=date_str,
                custom_template=custom_template,
                template_instructions=template_instructions,
            )
        except (LLMRateLimitError, LLMTransientError) as exc:
            raise _RetryableError(str(exc), error_code=error_codes.LLM_UNAVAILABLE) from exc

        out_path = save_note(
            note, self._label(job), job.get("folder", "Other"), vault_path, date_str=date_str,
            existing_path=job.get("output_note_path") or None,
        )
        q.update_job(job_id, output_note_path=out_path)

        if config.get("glossary_suggestions", True):
            try:
                terms = suggest_glossary_terms(transcript)
                if terms:
                    q.update_job(job_id, glossary_terms=json.dumps(terms, ensure_ascii=False))
            except Exception as exc:
                logger.debug("Glossary suggestion failed (non-fatal): %s", exc)


    def _save_transcript_only(self, job_id, job):
        """Transcript-only job (#82): write the transcript to the vault, done."""
        config = self._config_loader()
        vault_path = config.get("vault_path", "")
        if not vault_path:
            raise _RetryableError("vault_path not set — configure it in Settings",
                                  error_code=error_codes.VAULT_MISSING)
        self._save_job_transcript(job_id, job, vault_path, config)

    def _save_job_transcript(self, job_id, job, vault_path, config):
        """Save (or overwrite, on retry / later "Generate notes") the job's
        transcript file, with the user's scratch notes appended."""
        transcript_path = save_transcript(
            job.get("transcript") or "", self._label(job), vault_path,
            date_str=job.get("meeting_date", "") or "",
            existing_path=job.get("transcript_path") or None,
            scratch_notes=job.get("scratch_notes") or "",
            notes_heading=get_strings(config.get("ui_language", "en"))["heading_my_notes"],
        )
        if transcript_path:
            q.update_job(job_id, transcript_path=transcript_path)

    def _maybe_delete_recording(self, job_id):
        config = self._config_loader()
        if config.get("auto_delete_recordings"):
            job = q.get_job(job_id)
            if job.get("keep_audio") != 1:
                audio = job.get("audio_path") or job.get("recording_path")
                if audio and os.path.exists(audio):
                    try:
                        os.remove(audio)
                        q.update_job(job_id, audio_path=None)
                        logger.info("Auto-deleted recording for job %s", job_id)
                    except OSError as exc:
                        logger.warning("Could not delete recording %s: %s", audio, exc)
        elif config.get("max_recordings_gb", 0) > 0:
            _enforce_size_limit(config)


class _RetryableError(Exception):
    """Raised when a generation step fails but should be retried automatically."""

    def __init__(self, message="", error_code=error_codes.LLM_UNAVAILABLE):
        super().__init__(message)
        self.error_code = error_code


# Wait before retry N (1-based). Long enough to ride out a provider overload
# or short outage; ~52 minutes from the first failure to giving up.
RETRY_DELAYS = (30, 120, 300, 900, 1800)


def _now():
    return datetime.now(timezone.utc)


def _retry_delay(retries_so_far: int) -> int:
    return RETRY_DELAYS[min(retries_so_far, len(RETRY_DELAYS) - 1)]


def _is_due(job) -> bool:
    """Whether a queued job may be picked up now.

    Only an automatic retry (retry_count > 0) waits for next_attempt_at; a
    fresh job, or one the user re-queued with Retry (which resets
    retry_count to 0), runs immediately. An unreadable timestamp never
    blocks a job.
    """
    if not job.get("retry_count"):
        return True
    raw = job.get("next_attempt_at")
    if not raw:
        return True
    try:
        due = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return True
    if due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    return _now() >= due


def _enforce_size_limit(config):
    from pathlib import Path
    from app.config import DATA_DIR
    limit_bytes = config["max_recordings_gb"] * 1024 ** 3
    recordings_dir = os.path.join(DATA_DIR, "recordings")
    candidates = sorted(
        [j for j in q.list_jobs(status="done") if j.get("audio_path") and j.get("keep_audio") != 1],
        key=lambda j: j["created_at"],
    )
    for job in candidates:
        total = sum(f.stat().st_size for f in Path(recordings_dir).glob("*.mp3") if f.exists())
        if total <= limit_bytes:
            break
        audio = job["audio_path"]
        if os.path.exists(audio):
            try:
                os.remove(audio)
                q.update_job(job["id"], audio_path=None)
                logger.info("Size-limit cleanup: deleted %s", audio)
            except OSError as exc:
                logger.warning("Could not delete %s: %s", audio, exc)
