"""Screenshots of FuseMark's key screens, in English and Czech (#123).

    python tests/ui/screenshots.py [--out DIR] [--lang en,cs]

Starts the Flask app on a free local port against throwaway data (a temp
data dir, a fake vault, an in-memory keyring, fake audio devices, a database
seeded with one job in every state), then drives headless Chromium through
the recorder, both import popups, the job cards, every Settings tab and every
wizard step. Screenshots land in DIR/<lang>/ with an index.html to flip
through.

It doesn't judge looks, but exits 1 on hard breakage: a JS error, a console
error, a failed request (4xx/5xx), or a label rendered as "undefined" / "NaN"
/ "[object Object]".

Never touches real user data: every path the app writes to is redirected to
the temp dir before the app is imported, and keyring is replaced in memory.
Needs Playwright: pip install -r requirements-dev.txt; python -m playwright
install chromium.
"""

import argparse
import json
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

BAD_TEXT = re.compile(r"\bundefined\b|\bNaN\b|\[object Object\]")
# Settings tab ids, in sidebar order (English since #130).
SETTINGS_TABS = ["general", "data", "audio", "llm", "tools"]
# Wizard steps on the "Transcript + AI notes" path, in order (#126). The
# transcript-only path drops "llm"; its mode and last step are shot as well.
WIZARD_NOTES_PATH = ["welcome", "audio", "mode", "model", "llm", "folder"]


# ----------------------------------------------------------------------
# Throwaway environment — must run before anything imports app.server
# ----------------------------------------------------------------------

def isolate(root: Path):
    """Redirect every place the app reads/writes user data into root."""
    import keyring

    import app.config as cfg
    import app.glossary as glossary
    import app.queue as q

    cfg.DATA_DIR = str(root)
    cfg.CONFIG_PATH = str(root / "config.json")
    cfg.DEFAULTS["whisper_model_dir"] = str(root / "models")
    glossary.DATA_DIR = str(root)
    q.DB_PATH = str(root / "jobs.db")
    q.init_db()

    # In-memory keyring with a stored Anthropic key, so the notes UI renders
    # as for a configured user. Never reaches Windows Credential Manager.
    store = {("FuseMark-Anthropic", "api_key"): "sk-ant-fake"}
    keyring.get_password = lambda service, user: store.get((service, user))
    keyring.set_password = lambda service, user, pw: store.__setitem__((service, user), pw)
    keyring.delete_password = lambda service, user: store.pop((service, user), None)

    import app.server as server
    import app.transcription.local as local

    server._get_devices = lambda: [
        {"index": 3, "name": "Speakers (Realtek(R) Audio)", "is_input": False, "is_output": True, "is_loopback": False},
        {"index": 7, "name": "Speakers (Realtek(R) Audio) [Loopback]", "is_input": True, "is_output": False, "is_loopback": True},
        {"index": 1, "name": "Microphone Array (Intel® Smart Sound Technology for Digital Microphones)", "is_input": True, "is_output": False, "is_loopback": False},
    ]
    # Model status must not depend on the machine (or hit the network).
    local._model_is_downloaded = lambda model_dir, name: name == "large-v3-turbo"
    return cfg, q, server


def seed_vault(vault: Path):
    for folder in ("1to1", "Team", "Customers"):
        (vault / "FuseMark" / "Meetings" / folder).mkdir(parents=True, exist_ok=True)
    (vault / "FuseMark" / "Transcripts").mkdir(parents=True, exist_ok=True)
    templates = vault / "FuseMark" / "Templates"
    templates.mkdir(parents=True, exist_ok=True)
    for name in ("Meeting", "Sales call"):
        (templates / f"{name}.md").write_text("# {title}\n\n## Notes\n", encoding="utf-8")


def seed_jobs(q, vault: Path, root: Path):
    """One job per visible state. Created oldest first, so the list reads
    top-down from the newest."""
    def iso(minutes_ago):
        return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()

    def file(path: Path, text="x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)

    meetings = vault / "FuseMark" / "Meetings"
    transcripts = vault / "FuseMark" / "Transcripts"
    recordings = root / "recordings"

    jobs = {}

    def job(key, label, folder, status, minutes_ago, **fields):
        job_id = q.create_job(label=label, folder=folder)
        q.update_job(job_id, status=status, created_at=iso(minutes_ago), **fields)
        jobs[key] = job_id
        return job_id

    # Done, with a note, transcript, kept recording and glossary suggestions.
    job_id = job("note", "Quarterly planning", "Team", "done", 300, meeting_date="2026-12-04")
    q.update_job(
        job_id,
        output_note_path=file(meetings / "Team" / "2026-12-04 Quarterly planning.md"),
        transcript_path=file(transcripts / "2026-12-04 Quarterly planning.md"),
        transcript="We agreed on the Q1 roadmap.",
        audio_path=file(recordings / f"{job_id}.mp3", "x" * 4096),
        keep_audio=1,
        glossary_terms=json.dumps([
            {"canonical": "Roadmap Q1", "aliases": ["roadmapa"], "context": "planning"},
            {"canonical": "SAP ERP", "aliases": ["sap erp"], "context": "systems"},
        ]),
    )
    # Done, transcript only (#82) — gets the "Generate notes" button.
    job_id = job("transcript", "1:1 with Petra", "1to1", "done", 200, generate_notes=0,
                 transcript="Notes stay local.")
    q.update_job(job_id, transcript_path=file(transcripts / "2026-12-05 1to1 with Petra.md"))
    # Error with a fix button (#45).
    job("error", "Customer demo", "Customers", "error", 120,
        error_message="API key rejected (401).", error_code="api_key", transcript="Demo went well.")
    # Waiting to retry after a transient LLM error (#91).
    job("retry", "Standup", "Team", "queued", 60, transcript="Yesterday, today, blockers.",
        retry_count=2, error_message="Overloaded (529)", error_code="llm_unavailable",
        next_attempt_at=(datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat())
    # Transcribing, with progress.
    job("transcribing", "Design review", "Team", "transcribing", 20, progress=42, eta=95)
    # Queued, transcript only.
    job("queued", "Interview", "1to1", "queued", 5, generate_notes=0)
    return jobs


class FakeRecorder:
    """Just enough of app.recorder.Recorder for GET /level while 'recording'."""

    def levels(self):
        return {"system": 0.55, "mic": 0.3, "system_bytes": 1, "mic_bytes": 1,
                "system_silent": False, "mic_silent": False}


class FakeTestRecorder(FakeRecorder):
    """Quieter levels, so the wizard's bars show partly filled."""

    def levels(self):
        return {**super().levels(), "system": 0.11, "mic": 0.06}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ----------------------------------------------------------------------
# Browser run
# ----------------------------------------------------------------------

class Run:
    def __init__(self, page, base, out: Path):
        self.page, self.base, self.out = page, base, out
        self.problems = []
        self.shots = []
        self.current = "<start>"
        page.on("pageerror", lambda exc: self.problems.append(f"{self.current}: JS error: {exc}"))
        page.on("console", lambda msg: msg.type == "error"
                and self.problems.append(f"{self.current}: console error: {msg.text}"))
        page.on("response", lambda r: r.status >= 400
                and self.problems.append(f"{self.current}: HTTP {r.status} {r.url}"))

    def goto(self, path):
        self.page.goto(self.base + path, wait_until="load")
        self.page.wait_for_timeout(400)

    def shot(self, name, js=None, wait=300):
        self.current = name
        if js:
            self.page.evaluate(js)
        self.page.wait_for_timeout(wait)
        # Only visible text counts: a hidden template string isn't a bug.
        text = self.page.evaluate("document.body.innerText")
        for m in sorted(set(BAD_TEXT.findall(text))):
            self.problems.append(f"{name}: page shows '{m}'")
        path = self.out / f"{name}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path), full_page=True)
        self.shots.append(path)



def check_wizard_navigation(run: Run, lang):
    """Next/Back walk each mode's path in the real page (#126). modelReady is
    forced so Next on the model step never starts a real download."""
    walk = """mode => {
        document.querySelector(`input[name=wizard-mode][value=${mode}]`).checked = true;
        modelReady = true;
        showStep('welcome');
        const seen = [currentStep], counters = [document.getElementById('wizard-counter').textContent];
        while (currentStep !== 'folder' && seen.length < 10) {
            goNext(); seen.push(currentStep);
            counters.push(document.getElementById('wizard-counter').textContent);
        }
        goBack(); seen.push(currentStep);
        return {seen, last: counters[counters.length - 1]};
    }"""
    expected = {
        "notes": (WIZARD_NOTES_PATH + ["llm"], 6),
        "transcript": ([s for s in WIZARD_NOTES_PATH if s != "llm"] + ["model"], 5),
    }
    for mode, (steps, total) in expected.items():
        got = run.page.evaluate(walk, mode)
        if got["seen"] != steps or not got["last"].rstrip().endswith(str(total)):
            run.problems.append(f"{lang}: wizard {mode} path went {got}, expected {steps}, {total} steps")


def check_wizard_language_switch(run: Run, lang):
    """The welcome step's language switch saves, reloads and shows the
    other language; it's hidden on later steps."""
    other = "cs" if lang == "en" else "en"
    expected_prefix = {"en": "Step", "cs": "Krok"}[other]
    run.goto("/wizard")  # fresh page: the switch shows on the welcome step only
    with run.page.expect_navigation():
        run.page.click(f"#wizard-lang button[lang={other}]")
    counter = run.page.inner_text("#wizard-counter")
    if not counter.lower().startswith(expected_prefix.lower()):
        run.problems.append(f"{lang}: language switch to {other} shows counter {counter!r}")
    hidden = run.page.evaluate("showStep('audio'); getComputedStyle(document.getElementById('wizard-lang')).display")
    if hidden != "none":
        run.problems.append(f"{lang}: language switch still visible after the welcome step")

def run_language(run: Run, lang, cfg, q, server, jobs, base_config):
    def configure(**overrides):
        cfg.save({**base_config, "ui_language": lang, **overrides})

    p = f"{lang}/"
    configure()

    # -- Recorder + jobs panel ------------------------------------------
    run.goto("/")
    run.page.wait_for_function("document.querySelectorAll('#jobs-list .job').length >= 6")
    run.shot(p + "01-recorder")
    run.shot(p + "02-recorder-transcript-only", "document.getElementById('generate-notes').click()")
    run.shot(p + "02b-recorder-stays-local-tooltip", "document.getElementById('stays-local').focus()")
    # The jobs list scrolls inside the page, so a full-page shot would cut
    # cards off: use a window tall enough for every card instead.
    run.page.set_viewport_size({"width": 1200, "height": 2000})
    run.goto("/")
    run.page.wait_for_function("document.querySelectorAll('#jobs-list .job').length >= 6")
    run.shot(p + "03-jobs-collapsed")
    run.shot(p + "04-jobs-expanded",
             "document.querySelectorAll('#jobs-list .job-header-collapsed').forEach(h => h.click())",
             wait=600)
    run.page.set_viewport_size({"width": 1200, "height": 800})
    run.shot(p + "08-remove-confirm", f"deleteJob('{jobs['note']}')")
    run.goto("/")
    run.shot(p + "05-import-transcript", "openImportModal()")
    run.goto("/")
    run.shot(p + "06-import-audio", "openAudioModal()")
    run.shot(p + "06b-import-audio-transcript-only",
             "document.getElementById('audio-generate-notes').click()")

    # Recording in progress — a fake recorder behind the real service.
    svc = server._recording_service
    rec_job = q.create_job(label="Weekly sync", folder="Team")
    svc._recorder, svc._current_job_id, svc._started_at = FakeRecorder(), rec_job, time.monotonic() - 754
    try:
        run.goto("/")
        run.shot(p + "07-recording", wait=1200)
    finally:
        svc._recorder = svc._current_job_id = svc._started_at = None
        q.update_job(rec_job, status="error")  # delete_job only removes finished jobs
        q.delete_job(rec_job)

    # -- Settings ---------------------------------------------------------
    for i, tab in enumerate(SETTINGS_TABS, start=1):
        run.goto(f"/settings?tab={tab}#{tab}")
        run.shot(p + f"1{i}-settings-{tab}")
    run.goto("/settings?tab=llm#llm")
    run.shot(p + "16-settings-llm-tooltip", "document.querySelector('.info-tip').focus()")
    configure(generate_notes_default=False)
    run.goto("/settings?mode=transcript-only#llm")
    run.shot(p + "17-settings-llm-transcript-only")

    # -- Wizard -----------------------------------------------------------
    configure(setup_complete=False)
    run.goto("/wizard")
    check_wizard_navigation(run, lang)
    check_wizard_language_switch(run, lang)
    configure(setup_complete=False)  # the switch saved the other language
    run.goto("/wizard")
    # showStep() only from here: Next on the model step can start a real download.
    for n, step in enumerate(WIZARD_NOTES_PATH, start=1):
        run.shot(p + f"2{n}-wizard-{n}-{step}", f"showStep('{step}')")
    transcript_only = "document.querySelector('input[name=wizard-mode][value=transcript]').checked = true;"
    run.shot(p + "27-wizard-mode-transcript-only", transcript_only + "showStep('mode')")
    run.shot(p + "28-wizard-folder-transcript-only", "showStep('folder')")
    # A test recording in progress: live levels and countdown (#141). The
    # page polls /wizard/test-level, which reads this fake recorder.
    from app.routes import wizard
    wizard._test_recorder = FakeTestRecorder()
    try:
        run.shot(p + "22b-wizard-audio-test-recording",
                 "showStep('audio'); startTestLevels(document.getElementById('wizard-audio-status'))",
                 wait=700)
    finally:
        run.page.evaluate("stopTestLevels()")
        wizard._test_recorder = None
    # The last step while the model is still downloading: Done waits for it.
    run.shot(p + "29-wizard-folder-model-downloading",
             "modelReady = false; updateProgress(412, 1543); showStep('folder')")
    configure()


def write_index(out: Path, shots):
    rows = "\n".join(
        f'<figure><figcaption>{s.relative_to(out).as_posix()}</figcaption>'
        f'<img src="{s.relative_to(out).as_posix()}" loading="lazy"></figure>'
        for s in shots)
    (out / "index.html").write_text(
        "<!DOCTYPE html><meta charset=utf-8><title>FuseMark screenshots</title>"
        "<style>body{background:#222;color:#ddd;font:14px sans-serif;margin:24px}"
        "figure{margin:0 0 32px}img{max-width:100%;border:1px solid #444}</style>\n" + rows,
        encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=str(REPO / "screenshots"))
    ap.add_argument("--lang", default="en,cs")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    root = Path(tempfile.mkdtemp(prefix="fusemark-shots-"))
    try:
        cfg, q, server = isolate(root)
        vault = root / "vault"
        seed_vault(vault)
        jobs = seed_jobs(q, vault, root)
        base_config = {**cfg.DEFAULTS, "vault_path": str(vault), "setup_complete": True,
                       "default_template": "Meeting", "language": "cs", "notes_language": "en",
                       "output_device": 7, "input_device": 1}

        import logging
        from werkzeug.serving import make_server
        logging.getLogger("werkzeug").setLevel(logging.ERROR)  # no per-request log lines
        port = free_port()
        httpd = make_server("127.0.0.1", port, server.app, threaded=True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1200, "height": 800})
            run = Run(page, f"http://127.0.0.1:{port}", out)
            for lang in args.lang.split(","):
                run_language(run, lang.strip(), cfg, q, server, jobs, base_config)
            browser.close()
        httpd.shutdown()
    finally:
        shutil.rmtree(root, ignore_errors=True)

    write_index(out, run.shots)
    print(f"{len(run.shots)} screenshots in {out}  (open index.html)")
    if run.problems:
        print(f"\n{len(run.problems)} problem(s):")
        for problem in run.problems:
            print("  " + problem)
        return 1
    print("No page errors, console errors, failed requests or undefined labels.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
