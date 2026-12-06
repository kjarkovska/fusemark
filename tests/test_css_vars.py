"""Every CSS custom property the UI uses must be defined (#127).

An undefined var(--x) without a fallback silently resolves to nothing: the
model download progress bar was invisible (--accent) and several Settings
texts were bright instead of muted (--text-muted) for that reason.
"""

import glob
import os
import re

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FILES = (glob.glob(os.path.join(_ROOT, "static", "*.css"))
          + glob.glob(os.path.join(_ROOT, "static", "*.js"))
          + glob.glob(os.path.join(_ROOT, "templates", "*.html")))


def test_every_css_variable_is_defined_or_has_a_fallback():
    defined, used = set(), []
    for path in _FILES:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        defined.update(re.findall(r"(--[\w-]+)\s*:", text))
        rel = os.path.relpath(path, _ROOT)
        for m in re.finditer(r"var\((--[\w-]+)\s*(,)?", text):
            if not m.group(2):  # a fallback value makes an undefined name harmless
                used.append((m.group(1), rel))
    missing = sorted({f"{name} ({rel})" for name, rel in used if name not in defined})
    assert not missing, "CSS variables used but never defined: " + ", ".join(missing)
