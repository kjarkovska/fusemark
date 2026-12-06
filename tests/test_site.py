"""The GitHub Pages site (#72) builds, links resolve, and it stays private.

site/build.py is what the Pages workflow runs; a broken link, a missing image
or a third-party request would otherwise only show up on the live site.
"""

import importlib.util
import os
import re

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

pytest.importorskip("markdown")


def _load_build():
    spec = importlib.util.spec_from_file_location("site_build", os.path.join(_ROOT, "site", "build.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("site") / "_site")
    _load_build().build(out)
    return out


def _pages(out):
    return [f for f in os.listdir(out) if f.endswith(".html")]


def _read(out, name):
    with open(os.path.join(out, name), encoding="utf-8") as f:
        return f.read()


def test_build_publishes_pages_but_not_build_inputs(built):
    files = set(os.listdir(built))
    assert {"index.html", "privacy.html", "style.css", ".nojekyll"} <= files
    assert "build.py" not in files and "privacy.template.html" not in files
    assert os.path.isfile(os.path.join(built, "fonts", "InterVariable.woff2"))


def test_privacy_page_is_rendered_from_the_policy(built):
    html = _read(built, "privacy.html")
    assert "{{content}}" not in html
    assert "<h1>Privacy Policy</h1>" in html
    assert "What the developer collects" in html
    # Provider links are a list nested in item 1, not new numbered items.
    assert re.search(r"<li>.*?<ul>\s*<li>Anthropic", html, re.S)


def test_every_local_link_and_image_exists(built):
    missing = []
    for page in _pages(built):
        for ref in re.findall(r'(?:href|src)="([^"]+)"', _read(built, page)):
            if ref.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path = ref.split("#")[0]
            target = os.path.join(built, path) if path not in ("", "./") else os.path.join(built, "index.html")
            if not os.path.exists(target):
                missing.append(f"{page}: {ref}")
    for url in re.findall(r"url\('([^']+)'\)", _read(built, "style.css")):
        if not os.path.exists(os.path.join(built, url)):
            missing.append(f"style.css: {url}")
    assert not missing, missing


def test_pages_load_nothing_from_third_parties(built):
    """No CDN fonts, scripts or trackers: the site is as private as the app."""
    for page in _pages(built):
        html = _read(built, page)
        assert "<script" not in html, page
        for ref in re.findall(r'(?:src|<link[^>]*href)="([^"]+)"', html):
            assert not ref.startswith(("http://", "https://", "//")), f"{page}: {ref}"
    assert "http" not in _read(built, "style.css")


def test_download_button_points_at_the_installer_name_the_release_builds():
    with open(os.path.join(_ROOT, "installer", "setup.iss"), encoding="utf-8") as f:
        name = re.search(r"^OutputBaseFilename=(\S+)", f.read(), re.M).group(1)
    with open(os.path.join(_ROOT, "site", "index.html"), encoding="utf-8") as f:
        assert f"/releases/latest/download/{name}.exe" in f.read()
