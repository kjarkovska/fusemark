"""First-run setup wizard: LLM test, test recording, vault folder browse, completion."""

import logging
import os

from flask import Blueprint, jsonify, redirect, render_template, request, send_file

from app import config as cfg
from app import server
from app.exceptions import LLMAuthError, LLMRateLimitError
from app.i18n import get_strings

bp = Blueprint("wizard", __name__)

logger = logging.getLogger(__name__)

_PROVIDERS = ("anthropic", "openai", "mistral")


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
                           stored_keys=stored_keys)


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
    """Record 5 seconds; return filename. Blocks for the full 5s — UI must show spinner."""
    if server._recording_service.is_recording:
        return jsonify({"error": "Cannot test recording while a meeting is being recorded."}), 409

    # Test the devices picked on the page, not the saved ones: nothing is
    # saved until the wizard completes. A field left out falls back to config.
    config = cfg.load()
    data = request.get_json(silent=True) or {}
    try:
        devices = {field: cfg.parse_device_index(data[field]) if field in data else config.get(field)
                   for field in ("output_device", "input_device")}
    except (TypeError, ValueError) as exc:
        return jsonify({"error": f"Invalid setting: {exc}"}), 400
    recordings_dir = os.path.join(cfg.DATA_DIR, "recordings")
    os.makedirs(recordings_dir, exist_ok=True)
    filename = f"wizard_test_{int(server._time.time())}.mp3"
    filepath = os.path.join(recordings_dir, filename)
    r = server.Recorder(**devices)
    try:
        r.start()
        server._time.sleep(5)
        r.stop()
        r.save(filepath)
    except Exception as exc:
        logger.exception("Wizard test recording failed")
        # A throwaway 5-second test: unlike a real meeting (#88), its raw
        # partial WAVs are not worth keeping when the mix fails.
        r.discard()
        return jsonify({"error": str(exc)}), 500
    return jsonify({"filename": filename})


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
    return jsonify({"ok": True})


@bp.route("/wizard/reset", methods=["POST"])
def wizard_reset():
    with cfg.lock():
        config = cfg.load()
        config["setup_complete"] = False
        cfg.save(config)
    return jsonify({"ok": True})
