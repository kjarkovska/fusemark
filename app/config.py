import contextlib
import json
import logging
import os
import shutil
import threading
import time

logger = logging.getLogger(__name__)

DATA_DIR = os.path.join(os.environ["APPDATA"], "FuseMark")

SUPPORTED_LANGUAGES = [
    {"code": "cs",   "name": "Czech"},
    {"code": "en",   "name": "English"},
    {"code": "de",   "name": "German"},
    {"code": "fr",   "name": "French"},
    {"code": "pl",   "name": "Polish"},
    {"code": "sk",   "name": "Slovak"},
    {"code": "es",   "name": "Spanish"},
    {"code": "it",   "name": "Italian"},
    {"code": "auto", "name": "Auto-detect"},
]

WHISPER_MODEL_SIZES = {
    "large-v3-turbo": {"params": "809M", "disk_mb": 1500},
    "large-v3":       {"params": "1.5B",  "disk_mb": 3100},
}

DEFAULTS = {
    "vault_path": "",
    "output_device": None,
    "input_device": None,
    "whisper_model": "large-v3-turbo",
    "whisper_model_dir": os.path.join(
        os.environ.get("LOCALAPPDATA", DATA_DIR), "FuseMark", "models"),
    "log_level": "INFO",
    "default_template": "",
    "mode": "private",
    "transcription_provider": "whisper_local",
    "llm_provider": "anthropic",
    # Meeting language: what Whisper listens for ("auto" = detect) (#116).
    "language": "cs",
    # Legacy display name of `language`; kept in sync, no longer read.
    "language_name": "Czech",
    # Notes language: "same" = the meeting's language (the pre-#116
    # behaviour, so old configs keep working), or a language code.
    "notes_language": "same",
    "auto_delete_recordings": False,
    "max_recordings_gb": 5.0,
    "check_updates": True,
    "setup_complete": False,
    "ui_language": "en",
    "glossary_suggestions": True,
    # What a new recording produces: AI notes (True) or the transcript only,
    # fully local (False). Pre-sets the per-meeting checkbox (#82).
    "generate_notes_default": True,
}

CONFIG_PATH = os.path.join(DATA_DIR, "config.json")

_PROJECT_ROOT_CFG = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.json")

# Reentrant so a caller can hold lock() across a load-mutate-save sequence and still
# call save() (which also acquires this lock) without deadlocking itself.
_lock = threading.RLock()


def language_code_valid(code, allow_auto=True):
    """True if code is one of SUPPORTED_LANGUAGES (optionally excluding auto)."""
    return any(l["code"] == code for l in SUPPORTED_LANGUAGES
               if allow_auto or l["code"] != "auto")


def language_name(code):
    """English name of a language code ("auto" -> "Auto-detect"); the code
    itself if unknown."""
    return next((l["name"] for l in SUPPORTED_LANGUAGES if l["code"] == code), code)


def notes_language_name(meeting_code, notes_code):
    """The language name the LLM is told to write in (#116).

    "same" follows the meeting language; with an auto-detected meeting that is
    "Auto-detect", which the providers turn into "match the transcript"."""
    if not notes_code or notes_code == "same":
        return language_name(meeting_code or "auto")
    return language_name(notes_code)


@contextlib.contextmanager
def lock():
    """Hold the config lock across a load-mutate-save sequence so concurrent writers
    (e.g. the update-check background thread and a Settings save) can't drop each
    other's changes."""
    with _lock:
        yield


def load():
    os.makedirs(DATA_DIR, exist_ok=True)
    # One-time migration from project root (guard ensures this is skipped when CONFIG_PATH
    # is patched to a temp path in tests)
    _canonical = os.path.normcase(os.path.join(DATA_DIR, "config.json"))
    if os.path.normcase(CONFIG_PATH) == _canonical:
        if not os.path.exists(CONFIG_PATH) and os.path.exists(_PROJECT_ROOT_CFG):
            shutil.copy2(_PROJECT_ROOT_CFG, CONFIG_PATH)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError:
            backup_path = f"{CONFIG_PATH}.corrupt-{int(time.time())}"
            try:
                shutil.copy2(CONFIG_PATH, backup_path)
                logger.warning("config.json was corrupt — backed up to %s, using defaults", backup_path)
            except OSError:
                logger.warning("config.json was corrupt and could not be backed up — using defaults")
            return dict(DEFAULTS)
        # No model rewriting here: "large-v3" is a real choice offered in
        # Settings (#94). A Phase 1 migration used to force it back to
        # "large-v3-turbo" on every load, so the choice never took effect.
        return {**DEFAULTS, **data}
    return fresh_defaults()


def system_language():
    """"cs" if the Windows display language is Czech, else "en" — the only
    interface languages FuseMark has. Never raises."""
    try:
        import ctypes
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        return "cs" if langid & 0x3FF == 0x05 else "en"  # LANG_CZECH primary id
    except Exception:
        return "en"


def fresh_defaults():
    """Defaults for a fresh install: the interface and the meeting language
    follow Windows until the user picks something (the wizard has a switch)."""
    lang = system_language()
    return {**DEFAULTS, "ui_language": lang, "language": lang,
            "language_name": language_name(lang)}


def parse_device_index(value):
    """Settings/wizard device field → int index, or None for "system default".
    Raises ValueError for anything else (#100)."""
    if value in (None, "", "null"):
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid device index: {value!r}")
    index = int(value)  # ValueError / TypeError on junk
    if index < 0:
        raise ValueError(f"invalid device index: {value!r}")
    return index


def save(config):
    with _lock:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp_path = CONFIG_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, CONFIG_PATH)
