"""Tests for app/error_codes.py and its wiring into the worker (#45)."""
import os
import re

import pytest

from app import error_codes
from app.exceptions import (
    LLMAuthError, LLMRateLimitError, LLMRequestError, LLMTransientError,
    LLMTruncatedError, ModelNotReadyError,
)


@pytest.mark.parametrize("exc,code", [
    (LLMAuthError("bad key"), error_codes.API_KEY),
    (ModelNotReadyError("no model"), error_codes.MODEL_MISSING),
    (LLMRequestError("404"), error_codes.LLM_REQUEST),
    (LLMTruncatedError("cut"), error_codes.LLM_TRUNCATED),
    (LLMRateLimitError("429"), error_codes.LLM_UNAVAILABLE),
    (LLMTransientError("503"), error_codes.LLM_UNAVAILABLE),
    (RuntimeError("??"), error_codes.UNKNOWN),
])
def test_for_exception(exc, code):
    assert error_codes.for_exception(exc) == code


def test_for_exception_looks_at_the_cause():
    try:
        try:
            raise LLMAuthError("bad key")
        except LLMAuthError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert error_codes.for_exception(outer) == error_codes.API_KEY


def test_for_exception_honours_an_explicit_code():
    exc = Exception("x")
    exc.error_code = error_codes.VAULT_MISSING
    assert error_codes.for_exception(exc) == error_codes.VAULT_MISSING


def test_every_code_has_a_ui_string_in_both_languages():
    """The jobs panel maps each code to an err_<code> string (static/app.js)."""
    from app.i18n import TRANSLATIONS
    for lang in ("en", "cs"):
        for code in error_codes.ALL:
            assert f"err_{code}" in TRANSLATIONS[lang], (lang, code)


def test_every_code_is_mapped_in_app_js():
    js = open(os.path.join(os.path.dirname(__file__), "..", "static", "app.js"), encoding="utf-8").read()
    block = js[js.index("const ERROR_INFO = {"):]
    block = block[:block.index("};")]
    mapped = set(re.findall(r"^\s*(\w+):", block, re.MULTILINE))
    assert mapped == error_codes.ALL


def test_js_retry_count_matches_worker():
    from app.worker import MAX_RETRIES
    js = open(os.path.join(os.path.dirname(__file__), "..", "static", "app.js"), encoding="utf-8").read()
    assert f"const JOB_MAX_RETRIES = {MAX_RETRIES};" in js
