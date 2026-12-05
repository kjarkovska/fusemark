"""
error_codes.py — Machine-readable failure causes for jobs (#45)

Every place that puts a job into 'error' (or re-queues it for an automatic
retry) also stores one of these codes in jobs.error_code. The UI maps the
code to a plain-language sentence in the user's language plus a button that
fixes the cause; the raw error_message stays available under "Details".

Matching on the English message text in the browser would break as soon as
a message is reworded or shown in Czech — hence a separate, stable code.
"""

from app.exceptions import (
    LLMAuthError,
    LLMRateLimitError,
    LLMRequestError,
    LLMTransientError,
    LLMTruncatedError,
    ModelNotReadyError,
)

API_KEY = "api_key"                      # missing / rejected API key → Settings → AI
MODEL_MISSING = "model_missing"          # Whisper model not downloaded → Settings → AI
VAULT_MISSING = "vault_missing"          # vault folder not set → Settings → Data
AUDIO_CONVERT = "audio_convert"          # ffmpeg mix failed, raw audio kept → Retry
RECORDING_FAILED = "recording_failed"    # recording could not start / be saved / was interrupted
NO_SPEECH = "no_speech"                  # transcript came out empty
TRANSCRIPTION_FAILED = "transcription_failed"
LLM_REQUEST = "llm_request"              # permanent 4xx — the message carries the reason
LLM_TRUNCATED = "llm_truncated"          # note cut off at the token limit
LLM_UNAVAILABLE = "llm_unavailable"      # rate limit / overload / network — retried
UNKNOWN = "unknown"

ALL = {
    API_KEY, MODEL_MISSING, VAULT_MISSING, AUDIO_CONVERT, RECORDING_FAILED,
    NO_SPEECH, TRANSCRIPTION_FAILED, LLM_REQUEST, LLM_TRUNCATED,
    LLM_UNAVAILABLE, UNKNOWN,
}


def for_exception(exc: BaseException, default: str = UNKNOWN) -> str:
    """Map an exception (or its __cause__) to an error code."""
    for candidate in (exc, getattr(exc, "__cause__", None)):
        if candidate is None:
            continue
        code = getattr(candidate, "error_code", None)
        if code in ALL:
            return code
        if isinstance(candidate, LLMAuthError):
            return API_KEY
        if isinstance(candidate, ModelNotReadyError):
            return MODEL_MISSING
        if isinstance(candidate, LLMRequestError):
            return LLM_REQUEST
        if isinstance(candidate, LLMTruncatedError):
            return LLM_TRUNCATED
        if isinstance(candidate, (LLMRateLimitError, LLMTransientError)):
            return LLM_UNAVAILABLE
    return default
