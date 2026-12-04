import os
import pytest
import app.glossary as gl


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "FuseMark").mkdir()
    return str(tmp_path)


@pytest.fixture
def patched_path(vault, monkeypatch):
    """Make glossary_path() return a deterministic temp path for functions that don't accept vault_path."""
    expected = os.path.join(vault, "FuseMark", "Glossary.md")
    monkeypatch.setattr(gl, "glossary_path", lambda vp=None: expected)
    return expected


def _write_glossary(vault, rows):
    path = os.path.join(vault, "FuseMark", "Glossary.md")
    lines = [
        "# FuseMark Glossary",
        "",
        "| Term | Aliases | Context | Type |",
        "|------|---------|---------|------|",
    ]
    for r in rows:
        aliases = ", ".join(r.get("aliases", []))
        lines.append(f"| {r['canonical']} | {aliases} | {r.get('context','')} | {r.get('type','')} |")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


# ------------------------------------------------------------------
# load()
# ------------------------------------------------------------------

def test_load_missing_file(vault):
    result = gl.load(vault)
    assert result == {"terms": []}


def test_load_parses_table(vault):
    _write_glossary(vault, [
        {"canonical": "Jira", "aliases": ["Yira", "Džira"], "context": "Projektový nástroj", "type": "Tool"},
        {"canonical": "PR", "aliases": ["pé er"], "context": "Pull request", "type": "abbreviation"},
    ])
    result = gl.load(vault)
    terms = result["terms"]
    assert len(terms) == 2
    assert terms[0]["canonical"] == "Jira"
    assert terms[0]["aliases"] == ["Yira", "Džira"]
    assert terms[0]["context"] == "Projektový nástroj"
    assert terms[0]["type"] == "Tool"
    assert terms[1]["canonical"] == "PR"
    assert terms[1]["aliases"] == ["pé er"]


def test_load_empty_aliases(vault):
    _write_glossary(vault, [
        {"canonical": "Scrum", "aliases": [], "context": "Agile framework", "type": "other"},
    ])
    terms = gl.load(vault)["terms"]
    assert terms[0]["aliases"] == []


# ------------------------------------------------------------------
# build_whisper_prompt()
# ------------------------------------------------------------------

def test_build_prompt_empty(patched_path):
    result = gl.build_whisper_prompt()
    assert result == ""


def test_build_prompt_formats_terms(vault, patched_path):
    _write_glossary(vault, [
        {"canonical": "Jira", "aliases": ["Yira", "Džira"], "context": "", "type": ""},
        {"canonical": "PR", "aliases": ["pé er"], "context": "", "type": ""},
    ])
    result = gl.build_whisper_prompt()
    assert "Jira" in result
    assert "Yira" in result
    assert "Džira" in result
    assert "PR" in result
    assert "pé er" in result


def test_build_hotwords_is_canonical_only(vault, patched_path):
    _write_glossary(vault, [
        {"canonical": "Jira", "aliases": ["Yira", "Džira"], "context": "", "type": ""},
        {"canonical": "PR", "aliases": ["pé er"], "context": "", "type": ""},
    ])
    assert gl.build_whisper_hotwords() == "Jira, PR"


def test_build_hotwords_empty(patched_path):
    assert gl.build_whisper_hotwords() == ""


# ------------------------------------------------------------------
# add_terms()
# ------------------------------------------------------------------

def test_add_terms_new(vault, patched_path):
    new_term = {"canonical": "Slack", "aliases": [], "context": "Chat tool", "type": "product"}
    added = gl.add_terms([new_term])
    assert added == ["Slack"]
    terms = gl.load(vault)["terms"]
    assert any(t["canonical"] == "Slack" for t in terms)


def test_add_terms_dedup_case_insensitive(vault, patched_path):
    _write_glossary(vault, [
        {"canonical": "Jira", "aliases": [], "context": "", "type": ""},
    ])
    added = gl.add_terms([{"canonical": "jira", "aliases": [], "context": "", "type": ""}])
    assert added == []
    assert len(gl.load(vault)["terms"]) == 1


def test_add_terms_returns_added_names(vault, patched_path):
    terms = [
        {"canonical": "Slack", "aliases": [], "context": "", "type": ""},
        {"canonical": "Teams", "aliases": [], "context": "", "type": ""},
    ]
    added = gl.add_terms(terms)
    assert set(added) == {"Slack", "Teams"}


def test_add_terms_partial_dedup(vault, patched_path):
    _write_glossary(vault, [
        {"canonical": "Slack", "aliases": [], "context": "", "type": ""},
    ])
    added = gl.add_terms([
        {"canonical": "Slack", "aliases": [], "context": "", "type": ""},
        {"canonical": "Teams", "aliases": [], "context": "", "type": ""},
    ])
    assert added == ["Teams"]


def test_add_terms_dedups_against_existing_alias(vault, patched_path):
    """A new term whose canonical matches an EXISTING term's alias must be
    treated as a duplicate — otherwise the glossary ends up with the same
    name as both a canonical and an alias of something else."""
    _write_glossary(vault, [
        {"canonical": "Jira", "aliases": ["Yira"], "context": "", "type": ""},
    ])
    added = gl.add_terms([{"canonical": "Yira", "aliases": [], "context": "", "type": ""}])
    assert added == []
    assert len(gl.load(vault)["terms"]) == 1


# ------------------------------------------------------------------
# add_terms() — pipe/newline/backslash escaping (#35)
# ------------------------------------------------------------------

def test_add_terms_round_trips_pipe_in_context(vault, patched_path):
    """A literal '|' in a value must not be mistaken for a column separator
    on the next load — it used to corrupt the row into extra cells."""
    gl.add_terms([{"canonical": "Jira", "aliases": [], "context": "tracker | issues", "type": "product"}])
    terms = gl.load(vault)["terms"]
    assert len(terms) == 1
    assert terms[0]["canonical"] == "Jira"
    assert terms[0]["context"] == "tracker | issues"


def test_add_terms_round_trips_backslash_in_context(vault, patched_path):
    gl.add_terms([{"canonical": "Path", "aliases": [], "context": "C:\\Users\\x", "type": ""}])
    terms = gl.load(vault)["terms"]
    assert terms[0]["context"] == "C:\\Users\\x"


def test_add_terms_collapses_newline_in_context(vault, patched_path):
    """An embedded newline would otherwise break one table row across two
    physical lines, corrupting the table structure."""
    gl.add_terms([{"canonical": "Multi", "aliases": [], "context": "line one\nline two", "type": ""}])
    terms = gl.load(vault)["terms"]
    assert len(terms) == 1
    assert "\n" not in terms[0]["context"]
    assert "line one" in terms[0]["context"]
    assert "line two" in terms[0]["context"]


def test_add_terms_round_trips_pipe_in_alias(vault, patched_path):
    gl.add_terms([{"canonical": "Weird", "aliases": ["a|b"], "context": "", "type": ""}])
    terms = gl.load(vault)["terms"]
    assert terms[0]["aliases"] == ["a|b"]


def test_glossary_round_trip_with_czech_diacritics(vault, patched_path):
    gl.add_terms([{"canonical": "Džira", "aliases": ["Yira"], "context": "sledování úkolů", "type": "nástroj"}])
    terms = gl.load(vault)["terms"]
    assert terms[0]["canonical"] == "Džira"
    assert terms[0]["context"] == "sledování úkolů"
    assert "Džira" in gl.build_whisper_prompt()


# ------------------------------------------------------------------
# add_terms() — malformed LLM output (#35)
# ------------------------------------------------------------------

def test_add_terms_skips_non_dict_entries(vault, patched_path):
    added = gl.add_terms(["not a dict", None, 42, {"canonical": "Slack", "aliases": [], "context": "", "type": ""}])
    assert added == ["Slack"]


def test_add_terms_skips_entry_missing_canonical(vault, patched_path):
    added = gl.add_terms([{"aliases": [], "context": "", "type": ""}])
    assert added == []
    assert gl.load(vault)["terms"] == []


def test_add_terms_skips_blank_canonical(vault, patched_path):
    added = gl.add_terms([{"canonical": "   ", "aliases": [], "context": "", "type": ""}])
    assert added == []


def test_add_terms_coerces_string_aliases_to_list(vault, patched_path):
    added = gl.add_terms([{"canonical": "Solo", "aliases": "OnlyOne", "context": "", "type": ""}])
    assert added == ["Solo"]
    assert gl.load(vault)["terms"][0]["aliases"] == ["OnlyOne"]


def test_add_terms_truncates_overlong_fields(vault, patched_path):
    long_name = "x" * 500
    long_context = "y" * 5000
    gl.add_terms([{"canonical": long_name, "aliases": [], "context": long_context, "type": ""}])
    term = gl.load(vault)["terms"][0]
    assert len(term["canonical"]) == gl.MAX_CANONICAL_CHARS
    assert len(term["context"]) == gl.MAX_CONTEXT_CHARS


def test_add_terms_only_malformed_entries_writes_nothing(vault, patched_path):
    """All-malformed input must not create a Glossary.md at all."""
    gl.add_terms([None, "junk", {}])
    assert not os.path.exists(gl.glossary_path())


# ------------------------------------------------------------------
# add_terms() — vault_path parameter (#35)
# ------------------------------------------------------------------

def test_add_terms_accepts_explicit_vault_path(tmp_path):
    (tmp_path / "FuseMark").mkdir()
    added = gl.add_terms(
        [{"canonical": "Explicit", "aliases": [], "context": "", "type": ""}],
        vault_path=str(tmp_path),
    )
    assert added == ["Explicit"]
    assert gl.load(str(tmp_path))["terms"][0]["canonical"] == "Explicit"


# ------------------------------------------------------------------
# glossary_path()
# ------------------------------------------------------------------

def test_glossary_path_with_vault():
    result = gl.glossary_path("/my/vault")
    assert result == os.path.join("/my/vault", "FuseMark", "Glossary.md")


def test_glossary_path_without_vault(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "load", lambda: {"vault_path": ""})
    result = gl.glossary_path(None)
    assert result.endswith("Glossary.md")
    assert result.startswith(cfg.DATA_DIR)  # falls back to data directory (P1)


# ------------------------------------------------------------------
# load() — short/malformed rows
# ------------------------------------------------------------------

def test_load_skips_row_with_fewer_than_4_columns(vault):
    """A table row with < 4 pipe-delimited cells must be silently skipped."""
    path = os.path.join(vault, "FuseMark", "Glossary.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("# FuseMark Glossary\n\n")
        f.write("| Term | Aliases | Context | Type |\n")
        f.write("|------|---------|---------|------|\n")
        f.write("| Jira | Yira | Issue tracker | product |\n")  # valid
        f.write("| Short row |\n")                               # only 1 cell — skipped
    result = gl.load(vault)
    assert len(result["terms"]) == 1
    assert result["terms"][0]["canonical"] == "Jira"


# ------------------------------------------------------------------
# migrate_if_needed()
# ------------------------------------------------------------------

def test_migrate_if_needed_noop_when_no_json(tmp_path, monkeypatch):
    """No glossary.json present → function returns without creating Glossary.md."""
    glossary_md = tmp_path / "FuseMark" / "Glossary.md"
    monkeypatch.setattr(gl, "_LEGACY_JSON_PATH", str(tmp_path / "missing.json"))
    monkeypatch.setattr(gl, "glossary_path", lambda vp=None: str(glossary_md))

    gl.migrate_if_needed()

    assert not glossary_md.exists()


def test_migrate_if_needed_converts_json_to_md(tmp_path, monkeypatch):
    """Legacy glossary.json is converted to Glossary.md and then deleted."""
    import json

    legacy_json = tmp_path / "glossary.json"
    terms = [{"canonical": "JIRA", "aliases": ["Yira"], "context": "Issue tracker", "type": "product"}]
    legacy_json.write_text(json.dumps({"terms": terms}), encoding="utf-8")

    glossary_md = tmp_path / "FuseMark" / "Glossary.md"
    monkeypatch.setattr(gl, "_LEGACY_JSON_PATH", str(legacy_json))
    monkeypatch.setattr(gl, "glossary_path", lambda vp=None: str(glossary_md))

    gl.migrate_if_needed()

    assert not legacy_json.exists()
    assert glossary_md.exists()
    loaded = gl.load(str(tmp_path))
    assert any(t["canonical"] == "JIRA" for t in loaded["terms"])


def test_migrate_if_needed_preserves_json_on_failure(tmp_path, monkeypatch):
    """If migration fails (bad JSON), the source glossary.json is preserved."""
    legacy_json = tmp_path / "glossary.json"
    legacy_json.write_text("not valid json", encoding="utf-8")

    glossary_md = tmp_path / "FuseMark" / "Glossary.md"
    monkeypatch.setattr(gl, "_LEGACY_JSON_PATH", str(legacy_json))
    monkeypatch.setattr(gl, "glossary_path", lambda vp=None: str(glossary_md))

    gl.migrate_if_needed()  # must not raise

    assert legacy_json.exists()   # preserved because migration failed
    assert not glossary_md.exists()


# ------------------------------------------------------------------
# open_glossary()
# ------------------------------------------------------------------

def test_open_glossary_obsidian_vault_uses_uri(tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    vault = tmp_path / "MyVault"
    (vault / ".obsidian").mkdir(parents=True)  # marks it as an Obsidian vault
    with __import__("unittest.mock", fromlist=["patch"]).patch("os.startfile") as mock_start:
        gl.open_glossary(vault_path=str(vault))
    mock_start.assert_called_once()
    uri = mock_start.call_args[0][0]
    assert uri.startswith("obsidian://")
    assert "MyVault" in uri
    assert "Glossary" in uri


def test_open_glossary_non_obsidian_opens_md_file(tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    vault = tmp_path / "Notes"  # no .obsidian folder -> not an Obsidian vault
    md = vault / "FuseMark" / "Glossary.md"
    md.parent.mkdir(parents=True)
    md.write_text("# Glossary", encoding="utf-8")
    with __import__("unittest.mock", fromlist=["patch"]).patch("os.startfile") as mock_start:
        gl.open_glossary(vault_path=str(vault))
    mock_start.assert_called_once()
    opened = mock_start.call_args[0][0]
    assert not opened.startswith("obsidian://")
    assert opened.endswith("Glossary.md")


def test_open_glossary_non_obsidian_missing_file_does_not_call_startfile(tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    vault = tmp_path / "Notes"
    vault.mkdir()  # no .obsidian, and no Glossary.md created
    with __import__("unittest.mock", fromlist=["patch"]).patch("os.startfile") as mock_start:
        gl.open_glossary(vault_path=str(vault))
    mock_start.assert_not_called()


def test_open_glossary_no_vault_does_not_call_startfile(tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg.save({**cfg.DEFAULTS, "vault_path": ""})
    with __import__("unittest.mock", fromlist=["patch"]).patch("os.startfile") as mock_start:
        gl.open_glossary(vault_path="")
    mock_start.assert_not_called()


# ------------------------------------------------------------------
# add_terms() keeps the user's own content (#89)
# ------------------------------------------------------------------

_JIRA = {"canonical": "Jira", "aliases": ["Yira"], "context": "tracker", "type": "tool"}


def _path(vault):
    return os.path.join(vault, "FuseMark", "Glossary.md")


def _write_raw(vault, text, newline="\n"):
    with open(_path(vault), "w", encoding="utf-8", newline=newline) as f:
        f.write(text)


def _read_raw(vault):
    with open(_path(vault), "r", encoding="utf-8", newline="") as f:
        return f.read()


def test_add_terms_keeps_frontmatter_notes_and_other_sections(vault):
    original = (
        "---\ntags: [glossary]\n---\n"
        "# My glossary\n\nSome notes I wrote in Obsidian.\n\n"
        "| Term | Aliases | Context | Type |\n"
        "|------|---------|---------|------|\n"
        "| Slack | | chat | tool |\n"
        "\n## People\n\n- Alice — PM\n"
    )
    _write_raw(vault, original)

    assert gl.add_terms([_JIRA], vault) == ["Jira"]

    text = _read_raw(vault)
    assert text == original.replace(
        "| Slack | | chat | tool |\n",
        "| Slack | | chat | tool |\n| Jira | Yira | tracker | tool |\n",
    )
    assert [t["canonical"] for t in gl.load(vault)["terms"]] == ["Slack", "Jira"]


def test_add_terms_keeps_existing_rows_verbatim(vault):
    original = (
        "| Term | Aliases | Context | Type |\n"
        "|:-----|:--------|:--------|:-----|\n"
        "|Slack|Slak,  Slek|chat **bold**|tool|\n"
    )
    _write_raw(vault, original)
    gl.add_terms([_JIRA], vault)
    assert _read_raw(vault).startswith(original)


def test_add_terms_preserves_extra_columns(vault):
    _write_raw(vault,
        "| Term | Aliases | Context | Type | Owner |\n"
        "|---|---|---|---|---|\n"
        "| Slack | | chat | tool | Alice |\n")
    gl.add_terms([_JIRA], vault)
    text = _read_raw(vault)
    assert "| Slack | | chat | tool | Alice |\n" in text
    assert "| Jira | Yira | tracker | tool |  |\n" in text


def test_add_terms_refuses_unexpected_table_shape(vault):
    original = "| Name | Meaning |\n|---|---|\n| Slack | chat |\n"
    _write_raw(vault, original)
    with pytest.raises(gl.GlossaryFormatError):
        gl.add_terms([_JIRA], vault)
    assert _read_raw(vault) == original


def test_add_terms_appends_table_to_file_without_one(vault):
    _write_raw(vault, "# Glossary\n\nJust notes so far.")
    gl.add_terms([_JIRA], vault)
    text = _read_raw(vault)
    assert text.startswith("# Glossary\n\nJust notes so far.\n\n| Term | Aliases | Context | Type |\n")
    assert [t["canonical"] for t in gl.load(vault)["terms"]] == ["Jira"]


def test_add_terms_creates_missing_file(vault):
    gl.add_terms([_JIRA], vault)
    assert _read_raw(vault).startswith("# FuseMark Glossary\n\n| Term |")


def test_add_terms_table_at_end_of_file_without_trailing_newline(vault):
    _write_raw(vault, "| Term | Aliases | Context | Type |\n|---|---|---|---|\n| Slack | | chat | tool |")
    gl.add_terms([_JIRA], vault)
    assert _read_raw(vault).endswith("| Slack | | chat | tool |\n| Jira | Yira | tracker | tool |\n")


def test_add_terms_keeps_crlf_line_endings(vault):
    _write_raw(vault, "# G\r\n\r\n| Term | Aliases | Context | Type |\r\n|---|---|---|---|\r\n| Slack | | chat | tool |\r\n\r\nNotes\r\n", newline="")
    gl.add_terms([_JIRA], vault)
    text = _read_raw(vault)
    assert "| Slack | | chat | tool |\r\n| Jira | Yira | tracker | tool |\r\n\r\nNotes\r\n" in text
    assert "\n" not in text.replace("\r\n", "")


def test_load_ignores_later_tables(vault):
    _write_raw(vault,
        "| Term | Aliases | Context | Type |\n|---|---|---|---|\n| Slack | | chat | tool |\n"
        "\n## Other\n\n| Who | Role |\n|---|---|\n| Alice | PM |\n")
    assert [t["canonical"] for t in gl.load(vault)["terms"]] == ["Slack"]


def test_add_terms_write_is_atomic(vault, monkeypatch):
    """If the write fails part-way, the original file is untouched and no
    temp file is left in the vault."""
    original = "| Term | Aliases | Context | Type |\n|---|---|---|---|\n| Slack | | chat | tool |\n"
    _write_raw(vault, original)

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(gl.os, "replace", boom)

    with pytest.raises(OSError):
        gl.add_terms([_JIRA], vault)
    assert _read_raw(vault) == original
    assert os.listdir(os.path.join(vault, "FuseMark")) == ["Glossary.md"]
