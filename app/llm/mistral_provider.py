import json
import logging
from datetime import date

import keyring
from mistralai.client import Mistral

from app.exceptions import LLMAuthError, LLMRateLimitError, LLMTransientError, LLMTruncatedError
from app.glossary import load as load_glossary
from app import prompts
from app.llm._common import build_system_prompt, is_transient_status, request_error

logger = logging.getLogger(__name__)

MODEL = "mistral-small-latest"
KEYRING_SERVICE = "FuseMark-Mistral"
KEYRING_USERNAME = "api_key"
MAX_NOTE_TOKENS = 8192


def _get_api_key():
    key = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    if not key:
        raise LLMAuthError("Invalid API key for Mistral. Check Settings → API Keys.")
    return key


def set_api_key(key):
    keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, key)
    logger.info("Mistral API key saved to Windows Credential Manager.")


def test_connection(key: str) -> None:
    """Make a minimal API call to verify the key. Raises LLMAuthError or LLMRateLimitError."""
    try:
        client = Mistral(api_key=key)
        client.chat.complete(
            model=MODEL,
            max_tokens=1,
            messages=[{"role": "user", "content": "hi"}],
        )
    except Exception as exc:
        _handle_mistral_error(exc)


def _handle_mistral_error(exc):
    code = getattr(exc, "status_code", None) or getattr(exc, "http_status_code", None)

    # With a real HTTP status, classify by it alone — the old substring checks
    # ("429"/"401" anywhere in the message) could misfire on e.g. a request id.
    if isinstance(code, int) and not isinstance(code, bool):
        if code == 429:
            raise LLMRateLimitError(str(exc)) from exc
        if code == 401:
            raise LLMAuthError("Invalid API key for Mistral. Check Settings → API Keys.") from exc
        if is_transient_status(code):
            raise LLMTransientError(str(exc)) from exc
        raise request_error("Mistral", code, exc) from exc

    # No status (network-level failure, or an SDK error without one): fall
    # back to the message text.
    msg = str(exc).lower()
    if "rate limit" in msg:
        raise LLMRateLimitError(str(exc)) from exc
    if "unauthorized" in msg or "invalid api key" in msg:
        raise LLMAuthError("Invalid API key for Mistral. Check Settings → API Keys.") from exc
    if "timeout" in msg or "timed out" in msg or "connection" in msg:
        raise LLMTransientError(str(exc)) from exc
    raise exc


def generate_notes(transcript, label="", folder="", scratch_notes="", extra_context="", language="Czech", date_str="", custom_template="", template_instructions=""):
    """Generate structured meeting notes from a transcript. Returns markdown string."""
    client = Mistral(api_key=_get_api_key())
    glossary = load_glossary()
    today = date_str or date.today().isoformat()
    title = label or "Meeting"
    template = prompts.build_note_template(date=today, title=title)

    if language == "Auto-detect":
        lang_instruction = "Match the language of the transcript exactly."
    else:
        lang_instruction = f"Always write in {language}."

    system = build_system_prompt(
        lang_instruction=lang_instruction,
        template=template,
        glossary_json=json.dumps(glossary, ensure_ascii=False, indent=2),
        template_instructions=template_instructions,
    )

    user_parts = [f"Transcript:\n{transcript}"]
    if scratch_notes:
        user_parts.append(f"Rough notes:\n{scratch_notes}")
    if extra_context:
        user_parts.append(f"Context:\n{extra_context}")
    if label:
        user_parts.append(f"Meeting name: {label}")
    if folder:
        user_parts.append(f"Folder: {folder}")
    if custom_template:
        user_parts.append(f"Use this note structure:\n{custom_template}")

    try:
        response = client.chat.complete(
            model=MODEL,
            max_tokens=MAX_NOTE_TOKENS,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
        )
    except Exception as exc:
        _handle_mistral_error(exc)

    if response.choices[0].finish_reason == "length":
        raise LLMTruncatedError(
            "Note generation was truncated — the transcript may be too long for a single note."
        )

    return response.choices[0].message.content.strip()


def suggest_glossary_terms(transcript):
    """Identify up to 5 new glossary terms from the transcript. Returns list of dicts or []."""
    client = Mistral(api_key=_get_api_key())
    glossary = load_glossary()
    existing = [t["canonical"] for t in glossary.get("terms", [])]

    prompt = prompts.build_term_suggestion(
        transcript=transcript,
        existing_terms=", ".join(existing) if existing else "none",
    )

    try:
        response = client.chat.complete(
            model=MODEL,
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:
        _handle_mistral_error(exc)

    raw = response.choices[0].message.content.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()
    try:
        terms = json.loads(raw)
        return terms if isinstance(terms, list) else []
    except json.JSONDecodeError:
        logger.warning("Could not parse term suggestions: %s", raw[:200])
        return []
