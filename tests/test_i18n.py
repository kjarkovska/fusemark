from app.i18n import get_strings, TRANSLATIONS


def test_get_strings_en():
    s = get_strings("en")
    assert s["btn_start_recording"] == "Start recording"
    assert s["status_done"] == "Done"
    assert s["jobs_empty_title"] == "No recordings yet"


def test_get_strings_cs():
    s = get_strings("cs")
    assert s["btn_start_recording"] == "Spustit nahrávání"
    assert s["status_done"] == "Hotovo"
    assert s["jobs_empty_title"] == "Zatím žádné záznamy"


def test_get_strings_unknown_falls_back_to_en():
    s = get_strings("fr")
    assert s["btn_start_recording"] == "Start recording"
    assert s["nav_settings"] == "Settings"


def test_both_langs_have_identical_keys():
    en_keys = set(TRANSLATIONS["en"].keys())
    cs_keys = set(TRANSLATIONS["cs"].keys())
    assert en_keys == cs_keys, f"Key mismatch: {en_keys.symmetric_difference(cs_keys)}"


def test_get_strings_returns_dict():
    s = get_strings("en")
    assert isinstance(s, dict)
    assert len(s) > 50


def test_msg_update_available_has_version_placeholder():
    for lang in ("en", "cs"):
        assert "{version}" in TRANSLATIONS[lang]["msg_update_available"]


def test_msg_update_available_substitution():
    s = get_strings("en")
    result = s["msg_update_available"].replace("{version}", "1.2.3")
    assert "1.2.3" in result
    assert "{version}" not in result


# ------------------------------------------------------------------
# No user-visible Czech outside i18n.py (#130)
# ------------------------------------------------------------------

import os
import re

_CZECH = re.compile("[ěščřžýáíéúůňťďĚŠČŘŽÝÁÍÉÚŮŇŤĎ]")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Sample content, not UI: glossary docstring example, queue.py self-test data.
_ALLOWED = {
    ("app/glossary.py", "Jira, Yira, Džira, PR, pé er, pull request"),
    ("app/queue.py", "Ahoj světe."),
}


def test_no_czech_text_outside_i18n():
    found = []
    for top in ("app", "static", "templates"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(_ROOT, top)):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for name in filenames:
                if not name.endswith((".py", ".js", ".html", ".css", ".txt", ".md")):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, _ROOT).replace(os.sep, "/")
                if rel == "app/i18n.py":
                    continue
                with open(path, encoding="utf-8") as f:
                    for n, line in enumerate(f, 1):
                        if _CZECH.search(line) and not any(
                                rel == p and sample in line for p, sample in _ALLOWED):
                            found.append(f"{rel}:{n}: {line.strip()}")
    assert not found, "Czech text outside app/i18n.py — move it to i18n:\n" + "\n".join(found)


def test_no_czech_settings_tab_ids():
    with open(os.path.join(_ROOT, "templates", "settings.html"), encoding="utf-8") as f:
        html = f.read()
    tabs = re.findall(r'data-tab="([^"]+)"', html)
    assert tabs == ["general", "data", "audio", "llm", "tools"]
