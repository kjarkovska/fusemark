"""Build the GitHub Pages site (#72) into an output folder.

    python site/build.py [out_dir]      (default: _site)

Copies the hand-written pages and images from site/, the font and logo from
the app's static/ folder (one copy in the repo), and renders
docs/PRIVACY_POLICY.md into privacy.html so the policy has a single source.
Run by .github/workflows/pages.yml; needs the `markdown` package
(requirements-dev.txt).
"""

import os
import shutil
import sys

import markdown

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, "site")

# Files under site/ that are build inputs, not pages to publish.
_NOT_PUBLISHED = {"build.py", "privacy.template.html"}

# (source relative to the repo root, destination relative to the output)
_SHARED = [
    (os.path.join("static", "fonts", "InterVariable.woff2"), os.path.join("fonts", "InterVariable.woff2")),
    (os.path.join("static", "fonts", "LICENSE.txt"), os.path.join("fonts", "LICENSE.txt")),
    (os.path.join("static", "img", "logo-mark.svg"), os.path.join("img", "logo-mark.svg")),
]


def render_privacy() -> str:
    with open(os.path.join(ROOT, "docs", "PRIVACY_POLICY.md"), encoding="utf-8") as f:
        body = markdown.markdown(f.read())
    with open(os.path.join(SITE, "privacy.template.html"), encoding="utf-8") as f:
        page = f.read()
    return page.replace("{{content}}", body)


def build(out_dir: str) -> None:
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    shutil.copytree(SITE, out_dir, ignore=shutil.ignore_patterns(*_NOT_PUBLISHED, "__pycache__"))
    for src, dst in _SHARED:
        target = os.path.join(out_dir, dst)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, src), target)
    with open(os.path.join(out_dir, "privacy.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(render_privacy())
    # Plain static files: skip GitHub's Jekyll processing.
    open(os.path.join(out_dir, ".nojekyll"), "w").close()


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "_site")
    build(out)
    print(f"Site built in {out}")
