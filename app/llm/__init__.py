from typing import Callable, Dict, List

from app import config as cfg

# Contracts: signatures that every LLM provider module must expose.
# args: transcript, label, folder, scratch_notes, extra_context, language, date_str, custom_template, template_instructions
GenerateNotesCallable = Callable[[str, str, str, str, str, str, str, str, str], str]
# args: transcript
SuggestTermsCallable = Callable[[str], List[Dict]]


def generate_notes(transcript: str, label: str = "", folder: str = "", scratch_notes: str = "", extra_context: str = "", language: str = "Czech", date_str: str = "", custom_template: str = "", template_instructions: str = "") -> str:
    """Dispatch to the configured LLM provider. Returns markdown note string."""
    config = cfg.load()
    provider = config.get("llm_provider", "anthropic")
    if provider == "anthropic":
        from app.llm.anthropic_provider import generate_notes as _gen
        return _gen(transcript, label, folder, scratch_notes, extra_context, language, date_str, custom_template, template_instructions)
    if provider == "openai":
        from app.llm.openai_provider import generate_notes as _gen
        return _gen(transcript, label, folder, scratch_notes, extra_context, language, date_str, custom_template, template_instructions)
    if provider == "mistral":
        from app.llm.mistral_provider import generate_notes as _gen
        return _gen(transcript, label, folder, scratch_notes, extra_context, language, date_str, custom_template, template_instructions)
    raise ValueError(f"Unknown llm_provider: {provider}")


def suggest_glossary_terms(transcript: str) -> list:
    """Dispatch to the configured LLM provider. Returns list of term dicts."""
    config = cfg.load()
    provider = config.get("llm_provider", "anthropic")
    if provider == "anthropic":
        from app.llm.anthropic_provider import suggest_glossary_terms as _suggest
        return _suggest(transcript)
    if provider == "openai":
        from app.llm.openai_provider import suggest_glossary_terms as _suggest
        return _suggest(transcript)
    if provider == "mistral":
        from app.llm.mistral_provider import suggest_glossary_terms as _suggest
        return _suggest(transcript)
    raise ValueError(f"Unknown llm_provider: {provider}")


_KEYRING_SERVICES = {
    "anthropic": "FuseMark-Anthropic",
    "openai": "FuseMark-OpenAI",
    "mistral": "FuseMark-Mistral",
}


def has_api_key(provider: str | None = None) -> bool:
    """Whether an API key is stored for the given (default: configured)
    provider. Never raises — a keyring problem counts as "no key"."""
    if provider is None:
        provider = cfg.load().get("llm_provider", "anthropic")
    service = _KEYRING_SERVICES.get(provider)
    if not service:
        return False
    try:
        import keyring
        return bool(keyring.get_password(service, "api_key"))
    except Exception:
        return False
