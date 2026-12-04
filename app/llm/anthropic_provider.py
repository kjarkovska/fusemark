import json
import logging
from datetime import date

import anthropic
import keyring

from app.exceptions import LLMAuthError, LLMRateLimitError, LLMTransientError, LLMTruncatedError
from app.glossary import load as load_glossary
from app import prompts
from app.llm._common import build_system_prompt, is_transient_status, request_error

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-4-5-20251001"
KEYRING_SERVICE = "FuseMark-Anthropic"
KEYRING_USERNAME = "api_key"
MAX_NOTE_TOKENS = 8192


def _get_api_key():
    key = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    if not key:
        raise LLMAuthError("Invalid API key for Anthropic. Check Settings → API Keys.")
    return key


def set_api_key(key):
    keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, key)
    logger.info("Anthropic API key saved to Windows Credential Manager.")


def test_connection(key: str) -> None:
    """Make a minimal API call to verify the key. Raises LLMAuthError or LLMRateLimitError."""
    try:
        client = anthropic.Anthropic(api_key=key)
        client.messages.create(
            model=MODEL,
            max_tokens=1,
            messages=[{"role": "user", "content": "hi"}],
        )
    except anthropic.AuthenticationError as exc:
        raise LLMAuthError("Invalid API key for Anthropic.") from exc
    except anthropic.RateLimitError as exc:
        raise LLMRateLimitError("Rate limit reached.") from exc


def generate_notes(transcript, label="", folder="", scratch_notes="", extra_context="", language="Czech", date_str="", custom_template="", template_instructions=""):
    """Generate structured meeting notes from a transcript. Returns markdown string."""
    client = anthropic.Anthropic(api_key=_get_api_key())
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
        message = client.messages.create(
            model=MODEL,
            max_tokens=MAX_NOTE_TOKENS,
            system=system,
            messages=[{"role": "user", "content": "\n\n".join(user_parts)}],
        )
    except anthropic.RateLimitError as exc:
        raise LLMRateLimitError(str(exc)) from exc
    except anthropic.AuthenticationError as exc:
        raise LLMAuthError("Invalid API key for Anthropic. Check Settings → API Keys.") from exc
    except anthropic.APIConnectionError as exc:  # includes timeouts
        raise LLMTransientError(str(exc)) from exc
    except anthropic.APIStatusError as exc:
        if is_transient_status(exc.status_code):  # 5xx, 529 overloaded, 408/409
            raise LLMTransientError(str(exc)) from exc
        raise request_error("Anthropic", exc.status_code, exc) from exc

    if message.stop_reason == "max_tokens":
        raise LLMTruncatedError(
            "Note generation was truncated — the transcript may be too long for a single note."
        )

    return message.content[0].text.strip()


def suggest_glossary_terms(transcript):
    """Identify up to 5 new glossary terms from the transcript. Returns list of dicts or []."""
    client = anthropic.Anthropic(api_key=_get_api_key())
    glossary = load_glossary()
    existing = [t["canonical"] for t in glossary.get("terms", [])]

    prompt = prompts.build_term_suggestion(
        transcript=transcript,
        existing_terms=", ".join(existing) if existing else "none",
    )

    try:
        message = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.RateLimitError as exc:
        raise LLMRateLimitError(str(exc)) from exc
    except anthropic.AuthenticationError as exc:
        raise LLMAuthError("Invalid API key for Anthropic. Check Settings → API Keys.") from exc

    raw = message.content[0].text.strip()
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
