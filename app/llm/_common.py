"""Shared helpers for LLM provider modules."""

from app import prompts
from app.exceptions import LLMRequestError

# HTTP statuses worth retrying besides 5xx: request timeout, conflict, rate
# limit. Every other 4xx means the request itself is wrong and will fail
# the same way every time (#91).
_TRANSIENT_4XX = {408, 409, 429}


def is_transient_status(status_code) -> bool:
    """Whether an HTTP error status from an LLM provider is worth retrying.
    An unknown/missing code is treated as transient, matching the previous
    behavior, so an unexpected response never fails a job outright."""
    if not isinstance(status_code, int) or isinstance(status_code, bool):
        return True
    return status_code in _TRANSIENT_4XX or status_code >= 500


def request_error(provider: str, status_code, exc) -> LLMRequestError:
    """A user-readable, non-retryable error for a permanent 4xx rejection."""
    detail = str(exc)[:300]
    if status_code == 404:
        msg = (f"{provider} could not find the AI model FuseMark uses — it may have "
               f"been retired. Check for a FuseMark update. ({detail})")
    elif status_code in (400, 413):
        msg = (f"{provider} rejected the request ({status_code}) — the transcript may "
               f"be too long for one note. ({detail})")
    elif status_code == 403:
        msg = (f"{provider} refused access ({status_code}) — check that your API key "
               f"has access to this model and enough credit. ({detail})")
    else:
        msg = f"{provider} rejected the request ({status_code}): {detail}"
    return LLMRequestError(msg)


def build_system_prompt(lang_instruction: str, template: str, glossary_json: str,
                         template_instructions: str = "") -> str:
    """The global system prompt, plus an optional per-template addendum.

    template_instructions (from a vault template's <!-- fusemark:prompt -->
    block, see app/notes.py split_template_prompt) is concatenated AFTER
    prompts.build_note_system() returns, rather than folded into
    note_system.txt as a new placeholder. Adding a 4th required placeholder
    there would invalidate every existing user override of that prompt file
    via _PROMPTS["note_system"]["required"] — plain string concatenation
    keeps the prompt-file contract untouched, the same approach #51 used to
    thread custom_template through without touching note_system.txt.
    """
    system = prompts.build_note_system(
        lang_instruction=lang_instruction,
        template=template,
        glossary=glossary_json,
    )
    if template_instructions:
        system = f"{system}\n\n{template_instructions}"
    return system
