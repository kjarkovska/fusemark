"""
recording_service.py — Recording lifecycle for FuseMark

Owns the recorder instance and current-job state that previously lived as
module-level globals in server.py.  Flask routes delegate here; main.py
calls start_recording() / stop_recording() via server.py wrappers, which
also delegate here — so nothing outside this class touches the recorder.
"""

import logging
import os
import threading
import time
from typing import TYPE_CHECKING

from app import config as cfg
from app import error_codes
from app import queue as q
from app.utils import ffmpeg_available

if TYPE_CHECKING:  # avoid importing pyaudiowpatch at module load; Recorder is lazily imported in start()
    from app.recorder import Recorder

logger = logging.getLogger(__name__)


class RecordingService:
    def __init__(self, tray=None):
        self._recorder: Recorder | None = None
        self._current_job_id: str | None = None
        self._started_at: float | None = None  # time.monotonic() at start
        self._lock = threading.Lock()
        self._tray = tray
        self.on_recording = None  # optional callback(bool) — wired to taskbar update in main.py

    def set_tray(self, tray) -> None:
        self._tray = tray

    @property
    def tray(self):
        return self._tray

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recorder is not None

    @property
    def current_job_id(self) -> str | None:
        with self._lock:
            return self._current_job_id

    @property
    def elapsed_seconds(self) -> int:
        """Seconds since the current recording started, 0 if not recording.
        Lets the UI show the real duration when it picks up a recording it
        didn't start itself (tray, or a page reload) — #80."""
        with self._lock:
            if self._started_at is None:
                return 0
            return int(time.monotonic() - self._started_at)

    @property
    def recorder(self):
        """The live Recorder while a recording is in progress, else None.
        Used by GET /level to poll real signal levels."""
        with self._lock:
            return self._recorder

    def start(self, label: str = "", folder: str = "", template: str = "",
              generate_notes: bool = True, meeting_language: str | None = None) -> dict:
        from app.recorder import Recorder
        with self._lock:
            if self._recorder is not None:
                return {"error": "Already recording"}

            # Without ffmpeg the recording can't be turned into an mp3 at the
            # end — refuse up front instead of letting the user record a whole
            # meeting that then fails to save.
            if not ffmpeg_available():
                logger.error("Refusing to start recording: ffmpeg not found")
                return {"error": FFMPEG_MISSING_MESSAGE}

            # Job must exist before the recorder starts capturing, so its id
            # can name the partial WAV files on disk — that's what lets a
            # crash mid-recording be matched back to this job at the next
            # startup (see salvage_interrupted_recordings below).
            job_id = q.create_job(label=label, folder=folder)
            fields = {"generate_notes": 1 if generate_notes else 0}
            if template:
                fields["template"] = template
            if meeting_language:
                fields["meeting_language"] = meeting_language
            q.update_job(job_id, **fields)

            config = cfg.load()
            r = Recorder(
                output_device=config.get("output_device"),
                input_device=config.get("input_device"),
                session_id=job_id,
            )
            try:
                r.start()
            except Exception as exc:
                logger.error("Failed to start recording: %s", exc)
                q.update_job(job_id, status="error",
                             error_message=f"Recording could not be started: {exc}",
                             error_code=error_codes.RECORDING_FAILED)
                return {"error": str(exc)}
            self._recorder = r
            self._current_job_id = job_id
            self._started_at = time.monotonic()

        if self._tray:
            self._tray.set_recording(True)
            from app.i18n import current_strings
            self._tray.set_tooltip(current_strings()["tray_tooltip_recording"])
        if self.on_recording:
            self.on_recording(True)

        logger.info("Recording started, job %s", job_id)
        return {"job_id": job_id}

    def _notify_stopped(self):
        if self._tray:
            self._tray.set_recording(False)
            self._tray.set_tooltip("FuseMark")
        if self.on_recording:
            self.on_recording(False)

    def stop(self) -> dict:
        with self._lock:
            if self._recorder is None:
                return {"error": "Not recording"}

            r = self._recorder
            job_id = self._current_job_id
            self._recorder = None
            self._current_job_id = None
            self._started_at = None

        try:
            r.stop()
            audio_path = _audio_path_for(job_id)
            r.save(audio_path)
        except Exception as exc:
            logger.error("Failed to save recording for job %s: %s", job_id, exc)
            # Never discard here: if the mix failed, the partial WAVs are the
            # only copy of the meeting. Recorder.save() keeps them on an
            # ffmpeg failure; they can be re-mixed from the job's Retry button
            # or by salvage_interrupted_recordings() at the next startup.
            from app.recorder import has_partials
            if has_partials(job_id):
                message = (f"Recording could not be converted to mp3: {exc}. "
                           f"The raw audio was kept — fix the cause and press Retry.")
                code = error_codes.AUDIO_CONVERT
            else:
                message = f"Recording could not be saved: {exc}"
                code = error_codes.RECORDING_FAILED
            q.update_job(job_id, status="error", error_message=message, error_code=code)
            self._notify_stopped()
            return {"error": str(exc)}

        q.update_job(job_id, audio_path=audio_path, recording_path=audio_path)
        q.set_status(job_id, "queued")
        self._notify_stopped()

        logger.info("Recording stopped, job %s queued", job_id)
        return {"job_id": job_id, "audio_path": audio_path}


FFMPEG_MISSING_MESSAGE = (
    "ffmpeg was not found, so a recording could not be saved. Install ffmpeg "
    "and add it to PATH (or reinstall FuseMark), then restart the app."
)


def _audio_path_for(job_id: str) -> str:
    recordings_dir = os.path.join(cfg.DATA_DIR, "recordings")
    os.makedirs(recordings_dir, exist_ok=True)
    return os.path.join(recordings_dir, f"{job_id}.mp3")


def partials_are_salvageable(job: dict | None) -> bool:
    """Whether a job's leftover partial WAVs may still be its only audio.

    True for a job still in 'recording' (crashed mid-capture), and for an
    'error' job that has no mp3 (its mix failed). Partials belonging to any
    other job — or to no job at all — are stale and safe to delete.
    """
    if job is None:
        return False
    if job["status"] == "recording":
        return True
    if job["status"] == "error":
        audio = job.get("audio_path") or job.get("recording_path")
        return not (audio and os.path.exists(audio))
    return False


def remix_partials(job_id: str) -> str | None:
    """Mix a job's leftover partial WAVs into its mp3 and record the path on
    the job. Returns the mp3 path, or None if the mix failed (the partials
    are then kept for another attempt) or nothing usable was left."""
    from app.recorder import salvage_partial
    audio_path = salvage_partial(job_id, _audio_path_for(job_id))
    if audio_path:
        q.update_job(job_id, audio_path=audio_path, recording_path=audio_path)
    return audio_path


def salvage_interrupted_recordings() -> int:
    """Recover recordings whose raw audio never became an mp3: a job stuck in
    'recording' after a crash, or an 'error' job whose ffmpeg mix failed,
    whose partial WAVs are still on disk under recordings/.partial/.

    Call once at startup, before queue.recover_interrupted_jobs() marks any
    still-stuck 'recording' job as an error — a session salvaged here is
    queued for processing instead. If the mix fails again (e.g. ffmpeg still
    missing), the partials are kept and the job is marked 'error' with a
    message saying so, so the next startup or a manual Retry can try again.

    Also sweeps orphan partial files (no matching job, or a job that already
    has its audio) so .partial/ doesn't accumulate disk usage forever.

    Returns the number of jobs salvaged.
    """
    from app.recorder import discard_partials, has_partials, list_partial_sessions

    salvaged = 0
    for session_id in list_partial_sessions():
        job = q.get_job(session_id)

        if not partials_are_salvageable(job):
            discard_partials(session_id)
            continue

        if remix_partials(session_id):
            q.update_job(session_id, status="queued", error_message=None, error_code=None)
            salvaged += 1
            logger.info("Salvaged recording for job %s", session_id)
        elif has_partials(session_id):
            q.update_job(
                session_id, status="error",
                error_message=("Recording could not be converted to mp3. The raw audio "
                               "was kept — fix the cause (e.g. install ffmpeg) and press Retry."),
                error_code=error_codes.AUDIO_CONVERT,
            )
            logger.warning("Could not salvage recording for job %s — partials kept", session_id)
        else:
            logger.warning("Nothing recoverable for job %s", session_id)

    if salvaged:
        logger.info("Salvaged %d recording(s)", salvaged)
    return salvaged
