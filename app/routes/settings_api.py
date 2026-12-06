"""Settings persistence, autostart toggle, and Whisper model download/status."""

import os
import threading

from flask import Blueprint, jsonify, request

from app import config as cfg
from app import server

bp = Blueprint("settings_api", __name__)


@bp.route("/settings/save", methods=["POST"])
def route_settings_save():
    data = request.get_json(silent=True) or {}

    # Validate numeric fields before touching the config, so bad input is a
    # clear 400 instead of an unhandled 500 with nothing saved (#100).
    try:
        devices = {key: cfg.parse_device_index(data.get(key))
                   for key in ("output_device", "input_device")}
        max_gb = None
        if "max_recordings_gb" in data:
            max_gb = float(data["max_recordings_gb"])
            if not (max_gb >= 0) or max_gb == float("inf"):  # also rejects NaN
                raise ValueError("max_recordings_gb must be 0 or more")
    except (TypeError, ValueError) as exc:
        return jsonify({"ok": False, "error": f"Invalid setting: {exc}"}), 400

    with cfg.lock():
        config = cfg.load()
        old_ui_language = config.get("ui_language")
        for key in ("vault_path", "whisper_model", "log_level", "default_template", "llm_provider", "ui_language"):
            if key in data:
                config[key] = data[key]
        config.update(devices)
        lang_code = data.get("language")
        if lang_code and cfg.language_code_valid(lang_code):
            config["language"] = lang_code
            config["language_name"] = cfg.language_name(lang_code)
        notes_lang = data.get("notes_language")
        if notes_lang == "same" or cfg.language_code_valid(notes_lang, allow_auto=False):
            config["notes_language"] = notes_lang
        if "auto_delete_recordings" in data:
            config["auto_delete_recordings"] = bool(data["auto_delete_recordings"])
        if max_gb is not None:
            config["max_recordings_gb"] = max_gb
        if "check_updates" in data:
            config["check_updates"] = bool(data["check_updates"])
        if "glossary_suggestions" in data:
            config["glossary_suggestions"] = bool(data["glossary_suggestions"])
        if "generate_notes_default" in data:
            config["generate_notes_default"] = bool(data["generate_notes_default"])
        cfg.save(config)
    if config.get("ui_language") != old_ui_language:
        tray = server._recording_service.tray
        if tray:
            tray.refresh_menu()  # tray menu labels follow the UI language (#130)
    return jsonify({"ok": True})


@bp.route("/autostart", methods=["GET"])
def route_autostart_status():
    from app.autostart import is_enabled
    return jsonify({"enabled": is_enabled()})


@bp.route("/autostart", methods=["POST"])
def route_autostart_set():
    from app.autostart import enable, disable
    data = request.get_json(silent=True) or {}
    if data.get("enabled"):
        enable()
    else:
        disable()
    return jsonify({"ok": True})


@bp.route("/api/model-status")
def route_model_status():
    from app.transcription.local import _model_is_downloaded
    config = cfg.load()
    model_dir = config.get("whisper_model_dir", "")
    out = {}
    for name, info in cfg.WHISPER_MODEL_SIZES.items():
        dl = server._dl.get(name, {})
        downloaded = _model_is_downloaded(model_dir, name)
        if downloaded:
            server._dl.pop(name, None)
        is_downloading = dl.get("downloading", False) and not downloaded
        downloaded_mb = 0
        if is_downloading:
            from app.transcription.local import _repo_id
            cache_name = "models--" + _repo_id(name).replace("/", "--")
            cache_path = os.path.join(model_dir, cache_name)
            downloaded_mb = round(server._dir_size_mb(cache_path))
        out[name] = {
            "downloaded": downloaded,
            "downloading": is_downloading,
            "downloaded_mb": downloaded_mb,
            "error": dl.get("error"),
            "disk_mb": info["disk_mb"],
        }
    return jsonify(out)


@bp.route("/api/download-model", methods=["POST"])
def route_download_model():
    from app.transcription.local import _model_is_downloaded
    data = request.get_json(silent=True) or {}
    name = data.get("model")
    if name not in cfg.WHISPER_MODEL_SIZES:
        return jsonify({"ok": False, "error": "Unknown model"}), 400
    config = cfg.load()
    model_dir = config.get("whisper_model_dir", "")
    if _model_is_downloaded(model_dir, name):
        return jsonify({"ok": True})
    if server._dl.get(name, {}).get("downloading"):
        return jsonify({"ok": True})
    server._dl[name] = {"downloading": True, "downloaded_mb": 0, "error": None}

    def _run():
        # Mutate server._dl (not a local binding) so tests that
        # monkeypatch.setattr(srv, "_dl", {...}) after this closure is
        # created still observe the write against the replaced dict.
        try:
            os.makedirs(model_dir, exist_ok=True)
            from faster_whisper.utils import download_model
            download_model(name, cache_dir=model_dir)
            server._dl[name] = {"downloading": False, "downloaded_mb": 0, "error": None}
        except Exception as exc:
            server._dl[name] = {"downloading": False, "downloaded_mb": 0, "error": str(exc)}

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True})


@bp.route("/api/languages")
def route_languages():
    return jsonify(cfg.SUPPORTED_LANGUAGES)


@bp.route("/api/templates")
def route_templates():
    config = cfg.load()
    from app.notes import list_templates
    return jsonify(list_templates(config.get("vault_path", "")))


@bp.route("/open-log", methods=["POST"])
def route_open_log():
    log_path = os.path.join(cfg.DATA_DIR, "logs", "fusemark.log")
    if not os.path.exists(log_path):
        return jsonify({"error": "Log file not found"}), 404
    os.startfile(log_path)
    return jsonify({"ok": True})
