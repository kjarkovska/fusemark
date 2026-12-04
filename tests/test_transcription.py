import os
import sys
from unittest.mock import MagicMock, patch

import pytest

from app.exceptions import ModelNotReadyError
from app.transcription.local import MODEL_CACHE, _model_is_downloaded, _repo_id, transcribe_local
from app.utils import ffmpeg_exe


@pytest.fixture(autouse=True)
def clear_model_cache():
    MODEL_CACHE.clear()
    yield
    MODEL_CACHE.clear()


# ------------------------------------------------------------------
# ffmpeg_exe()
# ------------------------------------------------------------------

def test_ffmpeg_exe_dev_mode():
    with patch.object(sys, "frozen", False, create=True):
        assert ffmpeg_exe() == "ffmpeg"


def test_ffmpeg_exe_frozen(tmp_path):
    fake_exe = str(tmp_path / "fusemark.exe")
    with patch.object(sys, "frozen", True, create=True), \
         patch.object(sys, "executable", fake_exe):
        result = ffmpeg_exe()
    assert result == os.path.join(str(tmp_path), "ffmpeg.exe")


# ------------------------------------------------------------------
# _model_is_downloaded()
# ------------------------------------------------------------------

def test_model_not_downloaded_when_download_model_raises(tmp_path):
    with patch("faster_whisper.utils.download_model", side_effect=Exception("not cached")):
        assert _model_is_downloaded(str(tmp_path), "large-v3-turbo") is False


def test_model_downloaded_when_download_model_succeeds(tmp_path):
    with patch("faster_whisper.utils.download_model", return_value="/fake/path"):
        assert _model_is_downloaded(str(tmp_path), "large-v3-turbo") is True


def test_model_not_downloaded_hf_skeleton_dirs_not_enough(tmp_path):
    # HF cache creates blobs/refs/snapshots dirs immediately at download start —
    # a non-empty top-level dir must NOT count as downloaded.
    cache = tmp_path / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"
    (cache / "blobs").mkdir(parents=True)
    (cache / "snapshots").mkdir()
    with patch("faster_whisper.utils.download_model", side_effect=Exception("incomplete")):
        assert _model_is_downloaded(str(tmp_path), "large-v3-turbo") is False


def test_model_downloaded_checks_model_name_via_download_model(tmp_path):
    def fake_download(model, **kwargs):
        if model == "large-v3":
            return "/fake/path"
        raise Exception("not found")

    with patch("faster_whisper.utils.download_model", side_effect=fake_download):
        assert _model_is_downloaded(str(tmp_path), "large-v3-turbo") is False
        assert _model_is_downloaded(str(tmp_path), "large-v3") is True


# ------------------------------------------------------------------
# _repo_id() — HuggingFace repo mapping
# ------------------------------------------------------------------

def test_repo_id_large_v3_turbo():
    assert _repo_id("large-v3-turbo") == "mobiuslabsgmbh/faster-whisper-large-v3-turbo"


def test_repo_id_large_v3():
    assert _repo_id("large-v3") == "Systran/faster-whisper-large-v3"


def test_repo_id_unknown_falls_back_to_systran():
    assert _repo_id("no-such-model") == "Systran/faster-whisper-no-such-model"


# ------------------------------------------------------------------
# transcribe_local() — error paths
# ------------------------------------------------------------------

def test_transcribe_local_missing_audio_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        transcribe_local("/nonexistent/audio.mp3", "cs", None, "")


def test_transcribe_local_model_not_ready_raises(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")
    model_dir = tmp_path / "models"
    model_dir.mkdir()

    with patch("app.transcription.local.cfg") as mock_cfg:
        mock_cfg.load.return_value = {
            "whisper_model": "large-v3-turbo",
            "whisper_model_dir": str(model_dir),
        }
        with pytest.raises(ModelNotReadyError):
            transcribe_local(str(audio), "cs", None, "")


# ------------------------------------------------------------------
# transcribe_local() — language mapping
# ------------------------------------------------------------------

def _make_mock_model(segments=None):
    mock_info = MagicMock()
    mock_info.duration = 2.0
    mock_info.language = "en"
    mock_info.language_probability = 0.99
    mock_model = MagicMock()
    mock_model.transcribe.return_value = (segments or [], mock_info)
    return mock_model


def test_transcribe_local_auto_passes_none_to_whisper(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")
    mock_model = _make_mock_model()

    with patch("app.transcription.local.cfg") as mock_cfg, \
         patch("app.transcription.local._load_model", return_value=mock_model):
        mock_cfg.load.return_value = {
            "whisper_model": "large-v3-turbo",
            "whisper_model_dir": "/models",
        }
        transcribe_local(str(audio), "auto", None, "glossary hint")

    _, kwargs = mock_model.transcribe.call_args
    assert kwargs["language"] is None


def test_transcribe_local_explicit_language_passed_through(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")
    mock_model = _make_mock_model()

    with patch("app.transcription.local.cfg") as mock_cfg, \
         patch("app.transcription.local._load_model", return_value=mock_model):
        mock_cfg.load.return_value = {
            "whisper_model": "large-v3-turbo",
            "whisper_model_dir": "/models",
        }
        transcribe_local(str(audio), "cs", None, "")

    _, kwargs = mock_model.transcribe.call_args
    assert kwargs["language"] == "cs"


def test_transcribe_local_glossary_used_as_initial_prompt(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")
    mock_model = _make_mock_model()

    with patch("app.transcription.local.cfg") as mock_cfg, \
         patch("app.transcription.local._load_model", return_value=mock_model):
        mock_cfg.load.return_value = {
            "whisper_model": "large-v3-turbo",
            "whisper_model_dir": "/models",
        }
        transcribe_local(str(audio), "cs", None, "Jira, PR, Confluence")

    _, kwargs = mock_model.transcribe.call_args
    assert kwargs["initial_prompt"] == "Jira, PR, Confluence"


def _run_local(tmp_path, mock_model, glossary_prompt="", hotwords=""):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")
    with patch("app.transcription.local.cfg") as mock_cfg, \
         patch("app.transcription.local._load_model", return_value=mock_model):
        mock_cfg.load.return_value = {
            "whisper_model": "large-v3-turbo",
            "whisper_model_dir": "/models",
        }
        transcribe_local(str(audio), "cs", None, glossary_prompt, hotwords=hotwords)
    _, kwargs = mock_model.transcribe.call_args
    return kwargs


def test_transcribe_local_passes_hotwords(tmp_path):
    """#90: initial_prompt only seeds the first window; hotwords apply to all."""
    kwargs = _run_local(tmp_path, _make_mock_model(), "Jira, Yira", hotwords="Jira")
    assert kwargs["hotwords"] == "Jira"
    assert kwargs["initial_prompt"] == "Jira, Yira"


def test_transcribe_local_empty_hotwords_passed_as_none(tmp_path):
    kwargs = _run_local(tmp_path, _make_mock_model())
    assert kwargs["hotwords"] is None


def test_transcribe_local_warns_when_hotwords_exceed_budget(tmp_path, caplog):
    from app.transcription import local
    model = _make_mock_model()
    model.hf_tokenizer.encode.return_value.ids = list(range(local.PROMPT_TOKEN_BUDGET + 1))
    with caplog.at_level("WARNING", logger="app.transcription.local"):
        _run_local(tmp_path, model, hotwords="lots, of, terms")
    assert "only uses the first" in caplog.text


def test_transcribe_local_no_warning_within_budget(tmp_path, caplog):
    model = _make_mock_model()
    model.hf_tokenizer.encode.return_value.ids = [1, 2, 3]
    with caplog.at_level("WARNING", logger="app.transcription.local"):
        _run_local(tmp_path, model, hotwords="Jira")
    assert "only uses the first" not in caplog.text


# ------------------------------------------------------------------
# transcribe_local() — transcript assembly
# ------------------------------------------------------------------

def test_transcribe_local_joins_segments(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")

    seg1 = MagicMock(); seg1.text = "Hello "; seg1.end = 1.0
    seg2 = MagicMock(); seg2.text = " world"; seg2.end = 2.0
    mock_model = _make_mock_model(segments=[seg1, seg2])

    with patch("app.transcription.local.cfg") as mock_cfg, \
         patch("app.transcription.local._load_model", return_value=mock_model):
        mock_cfg.load.return_value = {
            "whisper_model": "large-v3-turbo",
            "whisper_model_dir": "/models",
        }
        result = transcribe_local(str(audio), "en", None, "")

    assert result == "Hello\nworld"


def test_transcribe_local_empty_segments_returns_empty_string(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")
    mock_model = _make_mock_model(segments=[])

    with patch("app.transcription.local.cfg") as mock_cfg, \
         patch("app.transcription.local._load_model", return_value=mock_model):
        mock_cfg.load.return_value = {
            "whisper_model": "large-v3-turbo",
            "whisper_model_dir": "/models",
        }
        result = transcribe_local(str(audio), "cs", None, "")

    assert result == ""


# ------------------------------------------------------------------
# transcribe() dispatcher
# ------------------------------------------------------------------

def test_dispatcher_unknown_provider_raises(tmp_path):
    from app.transcription import transcribe

    with patch("app.transcription.cfg") as mock_cfg, \
         patch("app.transcription.build_whisper_prompt", return_value=""):
        mock_cfg.load.return_value = {
            "transcription_provider": "deepgram",
            "language": "cs",
        }
        with pytest.raises(ValueError, match="Unknown transcription_provider"):
            transcribe("/some/audio.mp3")


def test_dispatcher_whisper_local_calls_transcribe_local(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")

    from app.transcription import transcribe

    with patch("app.transcription.cfg") as mock_cfg, \
         patch("app.transcription.build_whisper_prompt", return_value="hint"), \
         patch("app.transcription.build_whisper_hotwords", return_value="Jira"), \
         patch("app.transcription.local.transcribe_local", return_value="result") as mock_local:
        mock_cfg.load.return_value = {
            "transcription_provider": "whisper_local",
            "language": "en",
        }
        result = transcribe(str(audio), job_id="job-1")

    mock_local.assert_called_once_with(str(audio), "en", "job-1", "hint", hotwords="Jira")
    assert result == "result"


def test_dispatcher_passes_language_from_config(tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake")

    from app.transcription import transcribe

    with patch("app.transcription.cfg") as mock_cfg, \
         patch("app.transcription.build_whisper_prompt", return_value=""), \
         patch("app.transcription.build_whisper_hotwords", return_value=""), \
         patch("app.transcription.local.transcribe_local", return_value="") as mock_local:
        mock_cfg.load.return_value = {
            "transcription_provider": "whisper_local",
            "language": "de",
        }
        transcribe(str(audio))

    _, args, _ = mock_local.mock_calls[0]
    assert args[1] == "de"


# ------------------------------------------------------------------
# Provider contract — type alias + structural conformance
# ------------------------------------------------------------------

def test_transcribe_callable_alias_is_defined():
    from app.transcription import TranscribeCallable
    assert TranscribeCallable is not None


def test_transcribe_local_signature_matches_contract():
    import inspect
    from app.transcription.local import transcribe_local
    sig = inspect.signature(transcribe_local)
    params = list(sig.parameters)
    # The four contract args come first; hotwords is an optional extra.
    assert params[:4] == ["audio_path", "language", "job_id", "glossary_prompt"]
    assert params[4:] == ["hotwords"]
    assert sig.parameters["hotwords"].default == ""


def test_transcription_dispatcher_return_type_annotated():
    import inspect
    from app.transcription import transcribe
    hints = inspect.get_annotations(transcribe)
    assert hints.get("return") == str
