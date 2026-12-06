"""Job import (transcript/audio) and job list CRUD/actions."""

import json
import logging
import os

from flask import Blueprint, jsonify, request

from app import config as cfg
from app import queue as q
from app import server
from app.i18n import current_strings

logger = logging.getLogger(__name__)

bp = Blueprint("jobs", __name__)


@bp.route("/import-transcript", methods=["POST"])
def route_import_transcript():
    data = request.get_json(silent=True) or {}
    transcript = (data.get("transcript") or "").strip()
    if not transcript:
        return jsonify({"error": "transcript required"}), 400
    if len(transcript) > server.MAX_TRANSCRIPT_CHARS:
        return jsonify({"error": "transcript too large"}), 413

    job_id = q.create_job(
        label=data.get("label", ""),
        folder=data.get("folder", "Other"),
    )
    q.update_job(
        job_id,
        transcript=transcript,
        template=data.get("template", "") or None,
        meeting_date=data.get("meeting_date", "") or None,
    )
    q.set_status(job_id, "queued")

    _tooltip_import()
    return jsonify({"job_id": job_id})


def _tooltip_import():
    tray = server._recording_service.tray
    if tray:
        tray.set_tooltip(current_strings()["tray_tooltip_import"])


@bp.route("/import-audio", methods=["POST"])
def route_import_audio():
    if "audio" not in request.files:
        return jsonify({"error": "audio file required"}), 400
    file = request.files["audio"]
    if not file or file.filename == "":
        return jsonify({"error": "no file selected"}), 400

    allowed = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in allowed:
        return jsonify({"error": current_strings()["err_unsupported_format"].format(
            formats=", ".join(sorted(allowed)))}), 400

    data = request.form
    job_id = q.create_job(
        label=data.get("label", ""),
        folder=data.get("folder", "Other"),
    )

    recordings_dir = os.path.join(cfg.DATA_DIR, "recordings")
    os.makedirs(recordings_dir, exist_ok=True)
    audio_path = os.path.join(recordings_dir, f"{job_id}{ext}")
    file.save(audio_path)

    flag = data.get("generate_notes")
    generate_notes = (cfg.load().get("generate_notes_default", True) if flag is None
                      else flag.lower() in ("1", "true", "on", "yes"))
    q.update_job(
        job_id,
        audio_path=audio_path,
        recording_path=audio_path,
        template=data.get("template") or None,
        meeting_date=data.get("meeting_date") or None,
        scratch_notes=data.get("scratch_notes") or None,
        generate_notes=1 if generate_notes else 0,
        meeting_language=(data.get("meeting_language")
                          if cfg.language_code_valid(data.get("meeting_language")) else None),
    )
    q.set_status(job_id, "queued")
    _tooltip_import()
    return jsonify({"job_id": job_id})


@bp.route("/jobs")
def route_jobs():
    jobs = q.list_jobs()
    for job in jobs:
        audio = job.get("audio_path") or job.get("recording_path")
        job["audio_exists"] = not audio or os.path.exists(audio)
        # audio_exists is also true when a job never had audio (the Retry
        # button relies on that); has_audio means "a recording is on disk now".
        job["has_audio"] = bool(audio) and os.path.exists(audio)
        job["audio_bytes"] = os.path.getsize(audio) if job["has_audio"] else 0
        job["note_exists"] = bool(job.get("output_note_path")) and os.path.exists(job["output_note_path"])
        job["transcript_exists"] = bool(job.get("transcript_path")) and os.path.exists(job["transcript_path"])
    return jsonify(jobs)


@bp.route("/jobs", methods=["DELETE"])
def route_jobs_clear():
    q.clear_completed()
    return jsonify({"ok": True})


@bp.route("/jobs/<job_id>", methods=["DELETE"])
def route_job_delete(job_id):
    """Remove a finished job from the list, optionally recycling its files.

    Optional JSON body {"note": bool, "transcript": bool, "audio": bool}:
    each ticked file is moved to the Recycle Bin (restorable) first — but
    only the path FuseMark stored for this job, and only from inside the
    vault (note, transcript) or FuseMark's recordings folder (audio). If any
    ticked file can't be recycled, the job is kept so the user can retry.
    """
    from app.notes import is_inside_vault
    from app.utils import send_to_recycle_bin

    job = q.get_job(job_id)
    if job is None:
        return jsonify({"ok": True})  # already gone — removing is idempotent
    if job["status"] not in ("done", "error"):
        return jsonify({"error": "Only finished jobs can be removed."}), 409

    data = request.get_json(silent=True) or {}
    vault_path = cfg.load().get("vault_path", "")
    recordings_dir = os.path.join(cfg.DATA_DIR, "recordings")
    targets = [
        ("note", job.get("output_note_path"), vault_path),
        ("transcript", job.get("transcript_path"), vault_path),
        ("audio", job.get("audio_path") or job.get("recording_path"), recordings_dir),
    ]

    failed = []
    for what, path, allowed_root in targets:
        if not data.get(what) or not path or not os.path.exists(path):
            continue
        if not is_inside_vault(path, allowed_root):
            logger.warning("Refusing to recycle %s outside %s: %s", what, allowed_root, path)
            failed.append(what)
            continue
        try:
            send_to_recycle_bin(path)
            logger.info("Recycled %s of job %s: %s", what, job_id, path)
        except OSError as exc:
            logger.error("Could not recycle %s of job %s: %s", what, job_id, exc)
            failed.append(what)

    if failed:
        return jsonify({"ok": False, "failed": failed}), 500
    q.delete_job(job_id)
    return jsonify({"ok": True})


@bp.route("/jobs/<job_id>/retry", methods=["POST"])
def route_job_retry(job_id):
    job = q.get_job(job_id)
    if job is None:
        return jsonify({"error": "Job not found"}), 404
    if job["status"] != "error":
        return jsonify({"error": "Job is not in error state"}), 400
    audio = job.get("audio_path") or job.get("recording_path")
    if audio and not os.path.exists(audio):
        return jsonify({"error": "Recording file has been deleted. This job cannot be retried."}), 409

    # A recording whose mp3 mix failed (#88) has no audio_path yet, but its
    # raw partial WAVs were kept — re-mix them now so the job can proceed.
    if not audio and not job.get("transcript"):
        from app.recorder import has_partials
        from app.recording_service import remix_partials
        if has_partials(job_id):
            if not remix_partials(job_id):
                return jsonify({"error": "The raw recording still could not be converted to mp3 "
                                         "(is ffmpeg installed?). The audio is kept — try again "
                                         "after fixing the cause."}), 409

    q.update_job(job_id, status="queued", error_message=None, error_code=None, retry_count=0)
    return jsonify({"ok": True})


@bp.route("/jobs/<job_id>/generate-notes", methods=["POST"])
def route_job_generate_notes(job_id):
    """Turn a finished transcript-only job into a note (#82).

    Re-queues the job with generate_notes=1; it already has a transcript, so
    the import (generate-only) track picks it up — no second transcription.
    """
    from app.llm import has_api_key

    job = q.get_job(job_id)
    if job is None:
        return jsonify({"error": "Job not found"}), 404
    if job["status"] != "done" or job.get("output_note_path") or not (job.get("transcript") or "").strip():
        return jsonify({"error": "Only a finished transcript-only job can get notes."}), 409
    if not has_api_key():
        return jsonify({"error": "no_api_key"}), 400
    q.update_job(job_id, status="queued", generate_notes=1, retry_count=0,
                 error_message=None, error_code=None)
    return jsonify({"ok": True})


_OPENABLE = {"note": "output_note_path", "transcript": "transcript_path"}


@bp.route("/jobs/<job_id>/open", methods=["POST"])
def route_job_open(job_id):
    """Open a job's note or transcript in the notes app (#45).

    body {"what": "note" | "transcript"}. Only the path FuseMark stored for
    the job is opened, and only if it is still inside the configured vault.
    """
    from app.notes import is_inside_vault, open_in_notes_app

    job = q.get_job(job_id)
    if job is None:
        return jsonify({"error": "Job not found"}), 404
    data = request.get_json(silent=True) or {}
    column = _OPENABLE.get(data.get("what"))
    if column is None:
        return jsonify({"error": "what must be 'note' or 'transcript'"}), 400

    path = job.get(column)
    if not path or not os.path.exists(path):
        return jsonify({"error": "file_missing"}), 404
    vault_path = cfg.load().get("vault_path", "")
    if not is_inside_vault(path, vault_path):
        return jsonify({"error": "outside_vault"}), 403
    try:
        open_in_notes_app(path, vault_path)
    except OSError as exc:
        logger.error("Could not open %s for job %s: %s", column, job_id, exc)
        return jsonify({"error": "open_failed"}), 500
    return jsonify({"ok": True})


@bp.route("/jobs/<job_id>/context", methods=["POST"])
def route_job_context(job_id):
    data = request.get_json(silent=True) or {}
    q.update_job(job_id, extra_context=data.get("context", ""))
    return jsonify({"ok": True})


@bp.route("/jobs/<job_id>/audio", methods=["POST"])
def route_job_audio(job_id):
    job = q.get_job(job_id)
    if job is None:
        return jsonify({"error": "Job not found"}), 404

    data = request.get_json(silent=True) or {}
    keep = 1 if data.get("keep") else 0

    if not keep and job["status"] not in ("done", "error"):
        return jsonify({"error": "Cannot delete audio for a job still in progress."}), 400

    q.update_job(job_id, keep_audio=keep)

    if not keep:
        audio = job.get("audio_path") or job.get("recording_path")
        if audio and os.path.exists(audio):
            os.remove(audio)

    return jsonify({"ok": True})


@bp.route("/jobs/<job_id>/glossary", methods=["POST"])
def route_job_glossary(job_id):
    """Approve or dismiss the LLM's glossary-term suggestions for a job.

    body {"approve": ["Jira", "Kanban"]} — canonical names to add, matched
    case-insensitively against the job's own stored suggestions (never the
    client's own dicts — the server re-reads them from the DB, so the
    browser can't inject arbitrary glossary entries). [] or omitted = dismiss
    everything. Either way the job's glossary_terms column is cleared, so
    the suggestion card disappears from the jobs panel.
    """
    job = q.get_job(job_id)
    if job is None:
        return jsonify({"error": "Job not found"}), 404

    data = request.get_json(silent=True) or {}
    approve = {str(c).strip().lower() for c in (data.get("approve") or [])}

    try:
        suggested = json.loads(job.get("glossary_terms") or "[]")
        if not isinstance(suggested, list):
            suggested = []
    except (TypeError, ValueError):
        suggested = []

    to_add = [
        t for t in suggested
        if isinstance(t, dict) and str(t.get("canonical", "")).strip().lower() in approve
    ]

    added = []
    if to_add:
        from app.glossary import GlossaryFormatError, add_terms
        # On failure the suggestions are kept, so the user can fix the
        # cause (e.g. the table header in Glossary.md) and approve again.
        try:
            added = add_terms(to_add)
        except GlossaryFormatError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        except OSError as exc:
            logger.error("Could not write glossary for job %s: %s", job_id, exc)
            return jsonify({"ok": False, "error": "Could not write Glossary.md — is it open or read-only?"}), 500

    q.update_job(job_id, glossary_terms=None)
    return jsonify({"ok": True, "added": added})
