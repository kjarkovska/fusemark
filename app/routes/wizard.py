"""First-run setup wizard: LLM test, test recording, vault folder browse, completion."""

import glob
import logging
import os
import threading

from flask import Blueprint, jsonify, redirect, render_template, request, send_file

from app import config as cfg
from app import server
from app.exceptions import LLMAuthError, LLMRateLimitError
from app.i18n import get_strings
from app.utils import ffmpeg_available

bp = Blueprint("wizard", __name__)

logger = logging.getLogger(__name__)

_PROVIDERS = ("anthropic", "openai", "mistral")

# One test recording at a time; the running Recorder is read by
# /wizard/test-level so the page can show live levels (#141).
TEST_SECONDS = 5
_test_lock = threading.Lock()
_test_recorder = None


def _t():
    return get_strings(cfg.load().get("ui_language", "en"))


def delete_test_recordings():
    """Remove the wizard's throwaway wizard_test_*.mp3 files (#141). They
    used to stay in recordings/ until "Delete processed" removed them as
    orphans, counting toward the size cap meanwhile."""
    for path in glob.glob(os.path.join(cfg.DATA_DIR, "recordings", "wizard_test_*.mp3")):
        try:
            os.remove(path)
        except OSError:
            logger.warning("Could not delete wizard test recording %s", path)


@bp.route("/wizard")
def wizard():
    config = cfg.load()
    if config.get("setup_complete"):
        return redirect("/")
    devices = server._get_devices()
    t = get_strings(config.get("ui_language", "en"))
    # A re-run wizard can keep a key that is already in Credential Manager
    from app.llm import has_api_key
    stored_keys = {p: has_api_key(p) for p in _PROVIDERS}
    return render_template("wizard.html", config=config, devices=devices, t=t,
                           stored_keys=stored_keys, test_seconds=TEST_SECONDS)


@bp.route("/wizard/test-llm", methods=["POST"])
def wizard_test_llm():
    data = request.get_json(silent=True) or {}
    provider = data.get("provider", "").strip()
    key = data.get("key", "").strip()
    if not key:
        return jsonify({"ok": False, "error": "No key provided"}), 400
    try:
        if provider == "anthropic":
            from app.llm.anthropic_provider import test_connection
        elif provider == "openai":
            from app.llm.openai_provider import test_connection
        elif provider == "mistral":
            from app.llm.mistral_provider import test_connection
        else:
            return jsonify({"ok": False, "error": f"Unknown provider: {provider}"}), 400
        test_connection(key)
        return jsonify({"ok": True})
    except LLMAuthError as exc:
        return jsonify({"ok": False, "error": str(exc)})
    except LLMRateLimitError as exc:
        return jsonify({"ok": False, "error": str(exc)})
    except Exception:
        logger.exception("Wizard LLM test failed")
        return jsonify({"ok": False, "error": "Connection test failed"})


@bp.route("/wizard/test-recording", methods=["POST"])
def wizard_test_recording():
    """Record TEST_SECONDS; return filename. Blocks for the whole time; the
    page polls /wizard/test-level meanwhile for live levels."""
    global _test_recorder
    if server._recording_service.is_recording:
        return jsonify({"error": _t()["err_test_recording_busy"]}), 409
    if not ffmpeg_available():
        logger.error("Wizard test recording refused: ffmpeg not found")
        return jsonify({"error": _t()["err_ffmpeg_missing"]}), 409

    # Test the devices picked on the page, not the saved ones: nothing is
    # saved until the wizard completes. A field left out falls back to config.
    config = cfg.load()
    data = request.get_json(silent=True) or {}
    try:
        devices = {field: cfg.parse_device_index(data[field]) if field in data else config.get(field)
                   for field in ("output_device", "input_device")}
    except (TypeError, ValueError) as exc:
        return jsonify({"error": f"Invalid setting: {exc}"}), 400
    if not _test_lock.acquire(blocking=False):
        return jsonify({"error": _t()["err_test_recording_busy"]}), 409
    try:
        delete_test_recordings()  # only the latest test is ever played back
        recordings_dir = os.path.join(cfg.DATA_DIR, "recordings")
        os.makedirs(recordings_dir, exist_ok=True)
        filename = f"wizard_test_{int(server._time.time())}.mp3"
        filepath = os.path.join(recordings_dir, filename)
        r = server.Recorder(**devices)
        try:
            r.start()
            _test_recorder = r
            server._time.sleep(TEST_SECONDS)
            _test_recorder = None
            r.stop()
            r.save(filepath)
        except Exception:
            logger.exception("Wizard test recording failed")
            # A throwaway test: unlike a real meeting (#88), its raw
            # partial WAVs are not worth keeping when the mix fails.
            r.discard()
            return jsonify({"error": _t()["wizard_err_recording_log"]}), 500
        return jsonify({"filename": filename})
    finally:
        _test_recorder = None
        _test_lock.release()


@bp.route("/wizard/test-level")
def wizard_test_level():
    """Live levels of the running test recording. Always 200: the page
    polls on a race with the test's start and end."""
    recorder = _test_recorder
    if recorder is None:
        return jsonify({"recording": False, "system": 0.0, "mic": 0.0})
    levels = recorder.levels()
    return jsonify({"recording": True, "system": levels["system"], "mic": levels["mic"]})


@bp.route("/wizard/playback/<filename>")
def wizard_playback(filename):
    """Serve a temp recording for in-browser audio playback."""
    if "/" in filename or os.sep in filename or ".." in filename:
        return jsonify({"error": "Invalid filename"}), 403
    filepath = os.path.join(cfg.DATA_DIR, "recordings", filename)
    if not os.path.isfile(filepath):
        return jsonify({"error": "Not found"}), 404
    return send_file(filepath, mimetype="audio/mpeg")


@bp.route("/wizard/browse-folder", methods=["POST"])
def wizard_browse_folder():
    try:
        import webview
        windows = webview.windows
        if not windows:
            raise RuntimeError("no window")
        result = windows[0].create_file_dialog(webview.FOLDER_DIALOG)
        path = result[0] if result else ""
        return jsonify({"path": path})
    except Exception:
        _t = get_strings(cfg.load().get("ui_language", "en"))
        return jsonify({
            "path": "",
            "dev_mode": True,
            "message": _t.get("wizard_folder_dev_mode", "Folder browser unavailable — type the path manually."),
        }), 200


@bp.route("/wizard/ui-language", methods=["POST"])
def wizard_ui_language():
    """Language switch on the welcome step. A fresh install guesses from
    Windows (config.fresh_defaults); this corrects a wrong guess. During
    setup the meeting language follows too — the model step shows it to
    confirm."""
    lang = (request.get_json(silent=True) or {}).get("ui_language")
    if lang not in ("en", "cs"):
        return jsonify({"ok": False, "error": f"Invalid setting: ui_language={lang!r}"}), 400
    with cfg.lock():
        config = cfg.load()
        config["ui_language"] = lang
        if not config.get("setup_complete"):
            config["language"] = lang
            config["language_name"] = cfg.language_name(lang)
        cfg.save(config)
    tray = server._recording_service.tray
    if tray:
        tray.refresh_menu()  # tray labels follow the UI language (#130)
    return jsonify({"ok": True})


@bp.route("/wizard/complete", methods=["POST"])
def wizard_complete():
    data = request.get_json(silent=True) or {}
    try:
        devices = {field: cfg.parse_device_index(data.get(field))
                   for field in ("output_device", "input_device")}
    except (TypeError, ValueError) as exc:
        return jsonify({"ok": False, "error": f"Invalid setting: {exc}"}), 400

    notes_on = bool(data.get("generate_notes_default", True))
    provider = data.get("llm_provider") or cfg.load().get("llm_provider", "anthropic")
    if provider not in _PROVIDERS:
        return jsonify({"ok": False, "error": f"Invalid setting: llm_provider={provider!r}"}), 400
    key = (data.get("llm_key") or "").strip()
    # No path ends setup with AI notes on and no key to write them (#126)
    from app.llm import has_api_key
    if notes_on and not key and not has_api_key(provider):
        t = get_strings(cfg.load().get("ui_language", "en"))
        return jsonify({"ok": False, "error": t["wizard_err_notes_need_key"]}), 400
    if key:
        if provider == "anthropic":
            from app.llm.anthropic_provider import set_api_key
            set_api_key(key)
        elif provider == "openai":
            from app.llm.openai_provider import set_api_key
            set_api_key(key)
        elif provider == "mistral":
            from app.llm.mistral_provider import set_api_key
            set_api_key(key)
    # Hold the config lock across load-mutate-save, like /settings/save —
    # the startup update check writes config.json concurrently (#99).
    with cfg.lock():
        config = cfg.load()
        for field in ("whisper_model", "vault_path"):
            if field in data:
                config[field] = data[field]
        config["generate_notes_default"] = notes_on
        if notes_on:
            config["llm_provider"] = provider
        lang_code = data.get("language")
        if lang_code and cfg.language_code_valid(lang_code):
            config["language"] = lang_code
            config["language_name"] = cfg.language_name(lang_code)
        notes_lang = data.get("notes_language")
        if notes_lang == "same" or cfg.language_code_valid(notes_lang, allow_auto=False):
            config["notes_language"] = notes_lang
        config.update(devices)
        config["setup_complete"] = True
        cfg.save(config)
    delete_test_recordings()  # setup is done; nothing plays them back any more
    return jsonify({"ok": True})


@bp.route("/wizard/reset", methods=["POST"])
def wizard_reset():
    with cfg.lock():
        config = cfg.load()
        config["setup_complete"] = False
        cfg.save(config)
    return jsonify({"ok": True})
