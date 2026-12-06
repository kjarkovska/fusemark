import logging
import os
import re
from datetime import date

logger = logging.getLogger(__name__)

# Optional per-template instruction block: <!-- fusemark:prompt ... --> lets a
# vault template carry a few lines of behavioral steering for the LLM (e.g. a
# sales-call template: "be terse, extract objections and competitor mentions")
# layered on top of the structural sections the template already defines.
PROMPT_BLOCK_RE = re.compile(r"<!--\s*fusemark:prompt\s*(.*?)-->", re.DOTALL | re.IGNORECASE)
MAX_TEMPLATE_PROMPT_CHARS = 2000


def split_template_prompt(text):
    """Split a raw vault template into (skeleton, instructions).

    The instruction block(s) are removed from the skeleton so they can never
    leak into the generated note's output. Multiple blocks are concatenated
    with a space; the result is capped at MAX_TEMPLATE_PROMPT_CHARS. Returns
    (text, "") unchanged when no block is present — including when a block
    marker is malformed/unterminated, since the regex then simply won't match.
    """
    if not text:
        return "", ""
    blocks = PROMPT_BLOCK_RE.findall(text)
    if not blocks:
        return text, ""
    skeleton = PROMPT_BLOCK_RE.sub("", text).strip()
    instructions = " ".join(b.strip() for b in blocks if b.strip())
    return skeleton, instructions[:MAX_TEMPLATE_PROMPT_CHARS]


def list_templates(vault_path):
    """Return sorted list of template name stems from {vault}/FuseMark/Templates/."""
    if not vault_path:
        return []
    tdir = os.path.join(vault_path, "FuseMark", "Templates")
    if not os.path.isdir(tdir):
        return []
    return sorted(
        os.path.splitext(f)[0]
        for f in os.listdir(tdir)
        if f.endswith(".md")
    )


def load_template(vault_path, template_name):
    """Load a template file; return None if not found (caller falls back to built-in)."""
    if not vault_path or not template_name:
        return None
    # Guard against path traversal — only the bare file stem is allowed.
    template_name = os.path.basename(template_name)
    path = os.path.join(vault_path, "FuseMark", "Templates", f"{template_name}.md")
    if not os.path.exists(path):
        logger.warning("Template '%s' not found — using built-in", template_name)
        return None
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _unique_path(target_dir, filename):
    """Return filename, or a ' (2)', ' (3)', ... variant if it already exists in target_dir."""
    base, ext = os.path.splitext(filename)
    candidate = filename
    n = 2
    while os.path.exists(os.path.join(target_dir, candidate)):
        candidate = f"{base} ({n}){ext}"
        n += 1
    return candidate


def save_note(note_md, label, folder, vault_path, date_str="", existing_path=None):
    """
    Write the note markdown to {vault}/FuseMark/Meetings/{folder}/.
    Returns the path of the created file.

    If existing_path is given, overwrites that exact file — a retry of the same job
    reusing its own prior output. Otherwise, a same-day/same-label collision from a
    different job is uniquified rather than overwritten.
    """
    today = date_str or date.today().isoformat()

    # Guard against path traversal — only the bare folder name is allowed.
    folder = os.path.basename(folder or "")
    if folder in ("", ".", ".."):
        folder = "Other"

    target_dir = os.path.join(vault_path, "FuseMark", "Meetings", folder)
    os.makedirs(target_dir, exist_ok=True)

    note_md = re.sub(r'(?m)^(date:)\s*.*$', f'date: {today}', note_md, count=1)

    if existing_path:
        out_path = existing_path
    else:
        filename = f"{today} {label or 'Meeting'}.md"
        filename = "".join(c for c in filename if c not in r'\/:*?"<>|')
        out_path = os.path.join(target_dir, _unique_path(target_dir, filename))

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(note_md)

    logger.info("Note saved: %s", out_path)
    return out_path


def save_transcript(transcript_text, label, vault_path, date_str="", existing_path=None,
                    scratch_notes="", notes_heading="My notes"):
    """
    Save the raw transcript to {vault}/FuseMark/Transcripts/{date} {label}.md.
    Returns the saved path, or None if vault_path is not set.

    The user's scratch notes, if any, are appended under "## {notes_heading}"
    — in the file only, never in the transcript text sent to the LLM, which
    already gets them as a separate input (#82).

    If existing_path is given, overwrites that exact file — a retry of the same job
    reusing its own prior output. Otherwise, a same-day/same-label collision from a
    different job is uniquified rather than overwritten.
    """
    if not vault_path:
        logger.warning("vault_path not set — transcript not saved to vault")
        return None

    today = date_str or date.today().isoformat()
    label_clean = label or "Meeting"

    target_dir = os.path.join(vault_path, "FuseMark", "Transcripts")
    os.makedirs(target_dir, exist_ok=True)

    if existing_path:
        out_path = existing_path
    else:
        filename = "".join(c for c in f"{today} {label_clean}.md" if c not in r'\/:*?"<>|')
        out_path = os.path.join(target_dir, _unique_path(target_dir, filename))

    body = f"# {today} {label_clean}\n\n{transcript_text}\n"
    if scratch_notes and scratch_notes.strip():
        body += f"\n## {notes_heading}\n\n{scratch_notes.strip()}\n"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(body)

    logger.info("Transcript saved: %s", out_path)
    return out_path


def is_inside_vault(path, vault_path):
    """True if path resolves to a file inside vault_path.

    Guards the "open note" route: only files FuseMark saved into the vault
    may be opened, never an arbitrary path that ended up in the database.
    """
    if not path or not vault_path:
        return False
    try:
        real = os.path.realpath(path)
        vault = os.path.realpath(vault_path)
        return os.path.commonpath([real, vault]) == vault and real != vault
    except ValueError:  # different drives on Windows
        return False


def open_in_notes_app(path, vault_path):
    """Open a vault file in the user's notes app.

    An Obsidian vault (has a .obsidian/ folder) gets an obsidian:// URI so the
    note opens inside Obsidian; anything else opens in the default handler
    for .md files (Logseq, an editor, ...). Mirrors glossary.open_glossary().
    """
    from urllib.parse import quote
    if os.path.isdir(os.path.join(vault_path, ".obsidian")):
        os.startfile("obsidian://open?path=" + quote(os.path.realpath(path), safe=""))
    else:
        os.startfile(path)
