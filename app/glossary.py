"""
glossary.py — Glossary management for FuseMark

Stores the glossary as a Markdown table at {vault}/FuseMark/Glossary.md.
Falls back to {DATA_DIR}/Glossary.md if vault_path is not configured.

Public API (all backward-compatible):
  - glossary_path()       — resolve the current glossary file path
  - load()                — return {"terms": [...]} from the Markdown table
  - build_whisper_prompt() — canonical terms + aliases as a Whisper hint string
  - build_whisper_hotwords() — canonical terms only, for every-window hotwords
  - add_terms(new_terms)  — append new terms, deduplicate by canonical name/alias;
                            only the table's rows are added to — the rest of the
                            file (notes, frontmatter, extra columns) is kept
  - migrate_if_needed()   — one-time migration from legacy glossary.json
  - open_glossary()       — open Glossary.md in the notes app (Obsidian URI or default handler)
"""

import logging
import os
import re

logger = logging.getLogger(__name__)

from app.config import DATA_DIR
_PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
_LEGACY_JSON_PATH = os.path.join(_PROJECT_ROOT, "glossary.json")

MAX_CANONICAL_CHARS = 100
MAX_CONTEXT_CHARS = 300


# ------------------------------------------------------------------
# Path resolution
# ------------------------------------------------------------------

def glossary_path(vault_path=None):
    """Return the canonical path for Glossary.md."""
    if vault_path is None:
        from app import config as cfg
        vault_path = cfg.load().get("vault_path", "")
    if vault_path:
        return os.path.join(vault_path, "FuseMark", "Glossary.md")
    logger.warning(
        "vault_path not configured — glossary stored in data directory. "
        "Configure vault path in Settings to move it to the vault."
    )
    return os.path.join(DATA_DIR, "Glossary.md")


# ------------------------------------------------------------------
# Markdown table parsing and serialisation
#
# Cell values (canonical/alias/context/type) can contain characters that
# would otherwise corrupt the table structure — a literal "|" would split
# into extra cells, an embedded newline would break the row onto multiple
# lines. _escape_cell()/_unescape_cell() round-trip those characters through
# backslash escapes so any term text is safe to store.
# ------------------------------------------------------------------

def _escape_cell(value) -> str:
    """Make a value safe inside one Markdown pipe-table cell."""
    text = str(value if value is not None else "")
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return text.strip()


def _unescape_cell(value: str) -> str:
    """Inverse of _escape_cell."""
    result = []
    i = 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value) and value[i + 1] in "\\|":
            result.append(value[i + 1])
            i += 2
        else:
            result.append(value[i])
            i += 1
    return "".join(result)


def _split_row(line: str) -> list:
    """Split one Markdown table row into unescaped cell values."""
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    # Split on a "|" that isn't preceded by a backslash — an escaped pipe
    # inside a value must not be treated as a column separator.
    cells = re.split(r"(?<!\\)\|", line)
    return [_unescape_cell(c.strip()) for c in cells]


class GlossaryFormatError(ValueError):
    """Glossary.md has a table FuseMark can't safely write to."""


EXPECTED_COLUMNS = ("term", "aliases", "context", "type")


def _find_table(lines):
    """Return (start, end) of the first pipe-table block, or None.

    The block is the first run of consecutive lines starting with "|";
    end is exclusive. Only this block is FuseMark's — anything before or
    after it (frontmatter, notes, other sections) belongs to the user.
    """
    start = None
    for i, line in enumerate(lines):
        is_row = line.strip().startswith("|")
        if start is None and is_row:
            start = i
        elif start is not None and not is_row:
            return start, i
    return (start, len(lines)) if start is not None else None


def _parse_table(lines):
    """Parse the glossary pipe table (the first table in lines) into term dicts."""
    block = _find_table(lines)
    if block is None:
        return []
    terms = []
    header_seen = False
    for line in lines[block[0]:block[1]]:
        line = line.strip()
        cells = _split_row(line)
        if not header_seen:
            header_seen = True
            continue
        # Separator row: all non-empty cells contain only hyphens, colons, spaces
        if all(set(c).issubset(set("-: ")) for c in cells if c):
            continue
        if len(cells) < 4:
            continue
        aliases_raw = cells[1].strip()
        aliases = [a.strip() for a in aliases_raw.split(",") if a.strip()] if aliases_raw else []
        terms.append({
            "canonical": cells[0],
            "aliases": aliases,
            "context": cells[2],
            "type": cells[3],
        })
    return terms


_TABLE_HEADER = [
    "| Term | Aliases | Context | Type |",
    "|------|---------|---------|------|",
]


def _term_to_row(t, n_columns=4) -> str:
    """One term as a table row, padded with empty cells for any extra
    columns the user added to the table."""
    aliases_str = ", ".join(_escape_cell(a) for a in t.get("aliases", []))
    cells = [
        _escape_cell(t["canonical"]), aliases_str,
        _escape_cell(t.get("context", "")), _escape_cell(t.get("type", "")),
    ]
    cells += [""] * max(0, n_columns - len(cells))
    return "| " + " | ".join(cells) + " |"


def _terms_to_table_lines(terms):
    """Serialise a list of term dicts to a fresh Glossary.md (heading + table)."""
    return ["# FuseMark Glossary", ""] + _TABLE_HEADER + [_term_to_row(t) for t in terms]


# ------------------------------------------------------------------
# Public API
# ------------------------------------------------------------------

def load(vault_path=None):
    """Return the full glossary as {'terms': [...]}. Returns empty if file missing."""
    path = glossary_path(vault_path)
    if not os.path.exists(path):
        return {"terms": []}
    with open(path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    return {"terms": _parse_table(lines)}


def _atomic_write(path, text):
    """Write via a temp file + os.replace(), so a crash or a full disk can
    never leave a half-written Glossary.md in the user's vault."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _append_terms(new_terms, vault_path=None):
    """Append rows for new_terms to Glossary.md without touching anything else.

    Existing rows, extra columns, and everything outside the table
    (frontmatter, notes, other sections) are kept byte-for-byte (#89). A
    missing file is created; a file without a table gets one appended.
    Raises GlossaryFormatError if the table's first four columns aren't
    Term | Aliases | Context | Type — writing rows into a table we don't
    understand would put values under the wrong headings.
    """
    path = glossary_path(vault_path)
    if not os.path.exists(path):
        _atomic_write(path, "\n".join(_terms_to_table_lines(new_terms)) + "\n")
        return

    with open(path, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    block = _find_table(lines)

    if block is None:
        prefix = "" if not text or text.endswith(("\n", "\r")) else eol
        sep = "" if not text else eol
        rows = _TABLE_HEADER + [_term_to_row(t) for t in new_terms]
        _atomic_write(path, text + prefix + sep + eol.join(rows) + eol)
        return

    start, end = block
    header = [c.strip().lower() for c in _split_row(lines[start])]
    if tuple(header[:4]) != EXPECTED_COLUMNS:
        raise GlossaryFormatError(
            "Glossary.md's table must start with the columns "
            "Term | Aliases | Context | Type — fix the table header and try again."
        )
    n_columns = len(header)
    if not lines[end - 1].endswith(("\n", "\r")):
        lines[end - 1] += eol
    new_rows = [_term_to_row(t, n_columns) + eol for t in new_terms]
    lines[end:end] = new_rows
    _atomic_write(path, "".join(lines))


def build_whisper_prompt():
    """
    Build a short initial_prompt string for Whisper containing all canonical
    terms and their aliases. Whisper uses this to bias recognition toward
    known spellings.

    Example output:
      "Jira, Yira, Džira, PR, pé er, pull request"
    """
    glossary = load()
    terms = glossary.get("terms", [])
    if not terms:
        return ""
    parts = []
    for term in terms:
        parts.append(term["canonical"])
        parts.extend(term.get("aliases", []))
    return ", ".join(parts)


def build_whisper_hotwords():
    """
    Canonical glossary terms only, for faster-whisper's ``hotwords=``.

    Unlike initial_prompt (which only seeds the first ~30 s window),
    hotwords are prepended to every window's prompt, so the correct
    spellings keep steering recognition for the whole meeting (#90).
    Aliases are left out on purpose: they're the misrecognitions, and
    repeating them in every window would nudge Whisper toward them — the
    LLM step already maps aliases back to the canonical form.

    Example output: "Jira, PR"
    """
    terms = load().get("terms", [])
    return ", ".join(t["canonical"] for t in terms if t.get("canonical"))


def _normalize_term(raw) -> dict | None:
    """Coerce a raw term into a safe, well-typed dict, or None if unusable.

    new_terms can come straight from LLM JSON output (app/worker.py's
    suggest_glossary_terms) or a Flask request body — neither is guaranteed
    to be a well-formed {"canonical","aliases","context","type"} dict.
    """
    if not isinstance(raw, dict):
        return None
    canonical = str(raw.get("canonical") or "").strip()
    if not canonical:
        return None
    aliases_raw = raw.get("aliases") or []
    if isinstance(aliases_raw, str):
        aliases_raw = [aliases_raw]
    aliases = [str(a).strip() for a in aliases_raw if str(a).strip()]
    return {
        "canonical": canonical[:MAX_CANONICAL_CHARS],
        "aliases": aliases,
        "context": str(raw.get("context") or "").strip()[:MAX_CONTEXT_CHARS],
        "type": str(raw.get("type") or "").strip(),
    }


def add_terms(new_terms, vault_path=None):
    """
    Append a list of new term dicts to Glossary.md.

    Skips any malformed entry (not a dict, or missing/blank canonical) and
    any term whose canonical form already exists — case-insensitively,
    checked against both existing canonicals and existing aliases, so a new
    term can't collide with a name the glossary already knows under.

    Only appends rows; the rest of the file is left as the user wrote it.
    Raises GlossaryFormatError if the table has an unexpected shape.
    """
    glossary = load(vault_path)
    existing_terms = glossary.get("terms", [])
    existing_lower = set()
    for t in existing_terms:
        existing_lower.add(t["canonical"].lower())
        existing_lower.update(a.lower() for a in t.get("aliases", []))

    to_write = []
    for raw in new_terms:
        term = _normalize_term(raw)
        if term is None or term["canonical"].lower() in existing_lower:
            continue
        to_write.append(term)
        existing_lower.add(term["canonical"].lower())
        existing_lower.update(a.lower() for a in term["aliases"])
    added = [t["canonical"] for t in to_write]

    if added:
        _append_terms(to_write, vault_path)
        logger.info("Added: %s", ", ".join(added))
    else:
        logger.debug("No new terms to add.")

    return added


def migrate_if_needed():
    """
    One-time migration: convert legacy glossary.json to Glossary.md.
    Deletes the JSON file after successful migration.
    Called from main.py on startup — no-op if glossary.json does not exist.
    """
    if not os.path.exists(_LEGACY_JSON_PATH):
        return
    logger.info("Migrating glossary.json -> Glossary.md ...")
    try:
        import json
        with open(_LEGACY_JSON_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        add_terms(data.get("terms", []))
        os.remove(_LEGACY_JSON_PATH)
        logger.info("Migration complete. glossary.json deleted.")
    except Exception as exc:
        logger.error("Glossary migration failed (glossary.json preserved): %s", exc)


def open_glossary(vault_path=None):
    """Open Glossary.md in the user's notes app.

    If the vault is an Obsidian vault (has a ``.obsidian/`` folder), use the
    ``obsidian://`` URI scheme so it opens in Obsidian. Otherwise open the
    Markdown file directly in the system default handler (Logseq, editor, …).
    """
    if vault_path is None:
        from app import config as cfg
        vault_path = cfg.load().get("vault_path", "")
    if not vault_path:
        logger.warning("vault_path not set — cannot open glossary")
        return
    is_obsidian_vault = os.path.isdir(os.path.join(vault_path, ".obsidian"))
    try:
        if is_obsidian_vault:
            vault_name = os.path.basename(vault_path)
            os.startfile(f"obsidian://open?vault={vault_name}&file=FuseMark/Glossary")
        else:
            md_path = glossary_path(vault_path)
            if not os.path.exists(md_path):
                logger.warning("Glossary file not found, nothing to open: %s", md_path)
                return
            os.startfile(md_path)
    except Exception as exc:
        logger.error("Could not open glossary: %s", exc)
