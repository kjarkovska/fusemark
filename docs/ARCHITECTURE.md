# FuseMark — Architecture

**Last updated:** 2026-12-06 (main, v1.2 in progress)  
**Scope:** As-built architecture, plus a hexagonal-architecture review

Feature PRs that change modules, threads, job states or the data model update this file in the same PR. Product-level behaviour is described in `docs/BRIEF.md`.

---

## 1. Current Architecture — As Built

### 1.1 Module Map

```
app/
├── main.py              Entrypoint: logging, ffmpeg probe, DB init + startup recovery,
│                        starts worker / Flask / tray / updater, pywebview window on main thread,
│                        Win32 window icons, single-instance mutex, quit sequence
├── server.py            Flask app scaffolding: Host/Origin guard (before_request), 413 handler,
│                        shared helpers (devices, vault folders, recordings cleanup/size),
│                        RecordingService instance + start/stop wrappers, registers Blueprints
├── routes/              Flask Blueprints (HTTP adapter), one per concern:
│   ├── pages.py           /  /settings  (redirects to /wizard until setup is complete)
│   ├── recording.py       /start /stop /status /level /recordings/size /recordings/cleanup
│   ├── jobs.py            /jobs (list, clear, delete + recycle files), retry, generate-notes,
│   │                      open note/transcript, context, keep/delete audio, glossary approve,
│   │                      /import-transcript /import-audio
│   ├── settings_api.py    /settings/save (validated), autostart, Whisper model status/download,
│   │                      languages, templates, open log
│   ├── llm_keys.py        API key save/status, test stored key
│   ├── prompts_glossary.py open glossary, open prompts folder, prompt override status
│   ├── updates.py         update check / cached status, open https URL in browser
│   └── wizard.py          first-run wizard: LLM test, test recording + live levels + playback, browse folder,
│                          UI-language switch, complete (refuses AI notes without a key), reset
├── recording_service.py Recording lifecycle (start/stop, elapsed time, tray notify),
│                        ffmpeg-missing guard, re-mix of kept partials, startup salvage
├── recorder.py          WASAPI dual-stream capture streamed to partial WAVs, RMS level meter
│                        + silence detection, ffmpeg mix → mp3, WAV header repair / salvage
├── worker.py            Two-track job processor (audio / import), transcript-only branch,
│                        retry with backoff (next_attempt_at), auto-delete / size cap of recordings
├── queue.py             SQLite job store: schema + additive migrations, CRUD, state list,
│                        startup recovery of interrupted jobs
├── error_codes.py       Stable machine-readable failure causes stored in jobs.error_code
├── exceptions.py        ModelNotReadyError, LLMAuthError, LLMRateLimitError, LLMTransientError,
│                        LLMRequestError, LLMTruncatedError, TranscriptionAPIError
├── config.py            config.json load/save (atomic, corrupt-file recovery, RLock),
│                        DEFAULTS, supported languages, Whisper model sizes, language helpers,
│                        fresh-install defaults from the Windows display language
├── notes.py             Vault writer (notes, transcripts, collision-safe names), template list/load,
│                        <!-- fusemark:prompt --> split, is_inside_vault, open in notes app
├── glossary.py          Glossary.md table parse/append (atomic, dedup), Whisper prompt,
│                        legacy glossary.json migration, open in notes app
├── prompts.py           Prompt files: bundled defaults + user overrides, cache, validation,
│                        placeholder substitution
├── prompt_defaults/     note_system.txt, note_template.md, term_suggestion.txt
├── updater.py           GitHub releases check (24 h throttle, cached in config)
├── tray.py              pystray icon (idle/recording/transcribing), menu, thread-safe updates
├── autostart.py         HKCU Run key (frozen-aware)
├── i18n.py              TRANSLATIONS (en/cs), get_strings(), current_strings() for backend code
├── utils.py             ffmpeg path/probe, send_to_recycle_bin (SHFileOperationW)
├── version.py           VERSION (must match installer/setup.iss — test-enforced)
├── transcription/
│   ├── __init__.py      Dispatcher → transcribe(audio_path, job_id, language); TranscribeCallable
│   └── local.py         faster-whisper adapter: model check/load, progress + ETA to SQLite
└── llm/
    ├── __init__.py      Dispatcher → generate_notes(), suggest_glossary_terms(), has_api_key();
    │                    GenerateNotesCallable, SuggestTermsCallable
    ├── _common.py       Shared: transient-status check, LLMRequestError builder, build_system_prompt()
    ├── anthropic_provider.py   claude-haiku-4-5
    ├── openai_provider.py      gpt-4o-mini
    └── mistral_provider.py     mistral-small-latest

templates/   index.html (recorder + jobs panel + modals), settings.html (tabs), wizard.html
static/      app.js (main window + job cards), style.css, fonts/ (Inter, self-hosted), img/
installer/   build.spec (PyInstaller onedir), setup.iss (Inno Setup), README.md
site/        website for GitHub Pages: index.html, style.css, img/, privacy template, build.py (not part of the app)
tests/       pytest suite (autouse isolation of user data + keyring in conftest.py),
             js/ (node --test for app.js helpers), ui/screenshots.py (Playwright, en/cs)
```

### 1.2 Runtime Components and Data Flow

```mermaid
graph TD
    main["app/main.py<br/>init_db · salvage · recover · mutex · icons"]

    subgraph threads["Threads"]
        wa["worker-audio<br/>daemon"]
        wi["worker-import<br/>daemon"]
        flask["Flask / server.py + routes/<br/>daemon · localhost:5000"]
        tray["TrayIcon<br/>pystray run_detached"]
        upd["updater<br/>one-shot daemon"]
        wv["pywebview window<br/>main thread"]
    end

    main --> wa & wi & flask & tray & upd & wv

    wv -->|"HTTP (Host/Origin checked)"| flask
    tray -->|"start/stop/open/quit"| svc
    flask --> svc["RecordingService"]
    svc --> rec["Recorder"]
    rec --> partial["recordings/.partial/job_id.{system,mic}.wav"]
    partial -->|"stop: ffmpeg mix"| mp3["recordings/job_id.mp3"]
    svc -->|"job → queued"| db[("jobs.db")]

    wa -->|"poll 5 s: queued, no transcript, due"| db
    wi -->|"poll 5 s: queued, has transcript, due"| db
    wa --> tr["transcription → local.py<br/>faster-whisper · CPU · initial_prompt = glossary"]
    tr -->|"transcript"| save_t["notes.save_transcript()<br/>vault/FuseMark/Transcripts"]
    save_t -->|"generate_notes = 1"| llm["llm/ dispatcher<br/>anthropic · openai · mistral"]
    wi --> llm
    llm -->|"markdown"| save_n["notes.save_note()<br/>vault/FuseMark/Meetings/folder"]
    llm -.->|"optional"| sugg["suggest_glossary_terms()<br/>→ jobs.glossary_terms"]
```

**Startup order** (`main.main()`): single-instance mutex `Global\FuseMark` (a second instance exits) → logging → ffmpeg probe (warning only) → `q.init_db()` (migrations) → `salvage_interrupted_recordings()` (partial WAVs from a crash → mp3, job queued; also re-mixes `error` jobs whose mix failed) → `q.recover_interrupted_jobs()` (`transcribing`/`generating` → `queued`; leftover `recording` → `error`) → worker, Flask, tray, updater threads → `webview.start()`.

**Quit** (tray → Quit): flush an in-progress recording to disk (a failure is logged and doesn't block the exit), stop the worker, stop the tray, destroy the window, `os._exit(0)`. Closing the window only hides it.

**Shared state and locking:**
- `config.py` holds an `RLock`; `cfg.lock()` wraps load-modify-save sequences (settings save, wizard, updater cache).
- SQLite runs in WAL mode with `busy_timeout = 5000`; each call opens its own connection.
- The tray icon bitmap is only changed from the main thread (Win32); menu updates are thread-safe.

### 1.3 Job State Machine

```mermaid
stateDiagram-v2
    [*] --> recording : start()
    recording --> queued : stop() — mp3 mixed
    recording --> error : mix failed (partials kept, AUDIO_CONVERT) / save failed / crash with nothing to salvage

    queued --> transcribing : audio track (no transcript)
    queued --> generating : import track (transcript present)

    transcribing --> error : model missing / transcription failed / empty transcript
    transcribing --> done : generate_notes = 0 (transcript saved)
    transcribing --> generating : generate_notes = 1

    generating --> done : note saved
    generating --> queued : temporary error, under 5 retries (next_attempt_at = now + 30 s to 30 min)
    generating --> error : permanent error, or retries exhausted

    error --> queued : Retry (retry_count reset, partials re-mixed if needed)
    done --> queued : Generate notes on a transcript-only job (import track)
    done --> [*]
```

Notes:
- A job waiting out a retry delay is skipped by `_is_due()`, so it doesn't block jobs queued behind it. A missing vault folder is retried on the same schedule.
- Every transition into `error` (and every automatic retry) stores an `error_code` from `app/error_codes.py`; `static/app.js` maps it to an explanation and a fix button.
- `DELETE /jobs/<id>` only removes `done`/`error` jobs; it can also send the job's files to the Recycle Bin, only if they are inside the vault.
- After `done`, the worker deletes the recording if auto-delete is on and the user didn't choose Keep; otherwise it enforces the max-GB cap, oldest first.

### 1.4 Data Model

`jobs` table, created in `queue.py` and extended by the migrations in `init_db()` (additive only: a new column is one `ALTER TABLE ... ADD COLUMN`). Full column list with meanings: `docs/BRIEF.md` → Job Queue — Data Model.

Config: `%APPDATA%\FuseMark\config.json`, keys and defaults in `config.DEFAULTS`. Language-related keys:
- `language`: meeting language for Whisper; `"auto"` = detect.
- `notes_language`: `"same"`, or a fixed language code.
- `jobs.meeting_language`: per-meeting override of `language`.

`config.notes_language_name()` resolves the language the LLM writes in.

### 1.5 External Boundaries

```mermaid
graph LR
    subgraph proc["FuseMark process"]
        recorder["RecordingService<br/>+ Recorder"]
        worker["Worker (2 tracks)"]
        flask["Flask + Blueprints"]
        updater["updater"]
    end

    recorder --- wasapi["WASAPI<br/>pyaudiowpatch"]
    recorder --- ffmpeg["ffmpeg.exe<br/>(subprocess)"]
    worker --- whisper["faster-whisper<br/>local CPU"]
    worker --- llm["LLM APIs<br/>Anthropic / OpenAI / Mistral<br/>(AI notes only)"]
    worker --- cred["Windows Credential Manager<br/>keyring"]
    worker --- sqlite["SQLite jobs.db"]
    worker --- vault["Markdown vault<br/>Meetings · Transcripts · Glossary.md"]
    flask --- loop["127.0.0.1:5000<br/>pywebview only"]
    flask --- cfg["config.json · prompts/"]
    flask --- hf["Hugging Face<br/>(model download)"]
    flask --- shell["Windows shell<br/>open file / obsidian:// / Recycle Bin"]
    updater --- gh["GitHub releases API"]
```

### 1.6 Packaging

- `installer/build.spec` builds a PyInstaller onedir bundle. In a frozen build, assets, templates, static files and prompt defaults are resolved from `sys._MEIPASS`.
- `installer/setup.iss` builds the installer, which bundles ffmpeg, warns if WebView2 is missing, and removes the autostart Run-key value on uninstall.
- CI (`.github/workflows/ci.yml`) runs ruff, pytest, node tests and the UI screenshots on Windows. On a `v*` tag, `release.yml` checks that the tag matches `app/version.py`, runs the tests and builds the bundle.
- Supply chain (#145): every action is pinned to a commit SHA, checkouts don't keep the token, and workflows run with a read-only token and no secrets. The release build uses no cache. CI job `supply-chain` runs zizmor (workflow security) and pip-audit (pinned packages, including `requirements-audit.txt`); `dependency-review` checks dependency changes in PRs. `.github/dependabot.yml` proposes weekly pip/actions updates after a 7-day cooldown. Repo rulesets: `main` only through squash-merged PRs with required checks (no direct pushes, also for admins); `v*` tags can be created, moved or deleted only by admins. Secret scanning with push protection is on; only GitHub-owned actions are allowed. Outside contributors' PRs need approval before CI runs.
- The website (GitHub Pages, #72) is built from `site/` by `site/build.py`: it copies the hand-written pages and screenshots, takes the font and logo from `static/`, and renders `docs/PRIVACY_POLICY.md` into `privacy.html`. `.github/workflows/pages.yml` publishes it on pushes to `main` that touch those files. The rest of `docs/` is never served. Plain HTML and CSS, no scripts and no third-party requests (checked by `tests/test_site.py`).

---

## 2. Hexagonal Architecture Review

Hexagonal architecture (Ports & Adapters) divides the system into three zones:

- **Core** — domain entities, business rules, use cases; no framework imports, no I/O
- **Ports** — interfaces owned by the core; define what the core needs, not how
- **Adapters** — concrete implementations that plug into ports (Flask, SQLite, WASAPI, Anthropic SDK…)

The goal is that the core can be tested and reasoned about in isolation, and any adapter can be swapped without touching the core. This is a map, not a refactoring plan: the current structure works for a single-user desktop tool.

### 2.1 What the Current Architecture Gets Right

- **The provider dispatchers in `transcription/__init__.py` and `llm/__init__.py`** are ports in all but name. Each exposes one function and routes to the concrete provider. Callable type aliases document the contract, and conformance tests check it.
- **Domain exceptions plus `error_codes.py`.** Providers raise domain exceptions (`LLMAuthError`, `LLMTransientError`, …). `error_codes.for_exception()` maps them to stable codes, so neither the worker nor the UI matches on provider message text.
- **The job queue decouples recording from processing.** It is the boundary between the capture side and the pipeline side.
- **`app/llm/` has three interchangeable providers** sharing `_common.py`. Swapping providers needs no change to `worker.py`.
- **The HTTP adapter is split by concern** (`app/routes/`, #18) and only delegates. Recording lifecycle sits in `RecordingService`, which is testable without Flask.

### 2.2 Known Problems

Status key: ✅ fixed · 🔧 open, tracked in an issue · ⚖️ accepted trade-off (deliberately not fixed; revisit when its trigger happens).

#### ✅ Problem 1 — `server.py` was a god object — fixed (R1-1, then #18)

R1-1 moved the recording lifecycle into `app/recording_service.py`. #18 then split the routes into 8 Blueprints under `app/routes/`, verified as a pure move by diffing the `url_map`. `server.py` now holds only app scaffolding, the request guard and a few shared helpers. Route modules reach shared state as `server.X` at call time, so tests that monkeypatch `app.server` keep working.

#### ⚖️ Problem 2 — No application core layer (accepted)

There is no layer that states the use cases independently of how they are triggered. Pipeline logic lives in `worker._process_next()`, entangled with queue polling, tray callbacks, config reads and error bookkeeping. Recording logic lives in `recording_service.py`. A hexagonal core would look like:

```
class ProcessJobUseCase:
    def __init__(self, transcriber: TranscriptionPort, note_generator: NoteGenerationPort,
                 vault: VaultPort, jobs: JobRepositoryPort): ...
    def execute(self, job_id: str) -> None: ...
```

**Why accepted:** for a single-user desktop app with one transcription backend, a ports-and-use-cases refactor costs more than it brings. The worker is already well covered by tests through mocks.
**Revisit when:** a second transcription backend arrives (e.g. Parakeet, #108), a cloud or multi-user mode is planned, or the worker grows a third track.

#### 🔧 Problem 3 — `queue.py` conflates infrastructure and domain (#134)

`queue.py` owns both the domain state list and recovery rules, and the SQLite adapter. The transition rules themselves are spread across `worker.py`, `recording_service.py` and `routes/jobs.py` (retry, generate-notes), each writing `status` directly. A `Job` entity with explicit transitions would put them in one place. Today the state machine can only be tested through those callers, and a route's "check status, then write" is not atomic. #134 adds one guarded `queue.transition()` with an allowed-transitions table, checked by a test against the §1.3 diagram.

#### ⚖️ Problem 4 — Config is ambient (partly fixed in R1-3, rest accepted)

`Worker` takes an injectable `config_loader`. Route handlers, `transcription/__init__.py`, `glossary.py` and `updater.py` still call `cfg.load()` directly. Tests cope via the autouse fixture that redirects the data directory to a temp folder.

**Why accepted:** injecting config into every route and helper adds plumbing with no visible gain while the fixture keeps tests isolated.
**Revisit when:** tests need two different configs in one process, or config moves out of `config.json`.

#### ✅ Problem 5 — Ports lacked interface definitions — fixed in R1-2

Both dispatchers export `Callable` type aliases describing the provider contract:
- `TranscribeCallable = Callable[[str, str, Optional[str], str], str]` (audio_path, language, job_id, glossary_prompt)
- `GenerateNotesCallable = Callable[[str, str, str, str, str, str, str, str, str], str]` (transcript, label, folder, scratch_notes, extra_context, language, date_str, custom_template, template_instructions)
- `SuggestTermsCallable = Callable[[str], List[Dict]]`

#### ⚖️ Problem 6 — `worker._generate()` crosses several layers (partly fixed in R1-3, rest accepted)

It still loads the template, saves the transcript, calls the LLM, saves the note, writes SQLite and requests glossary suggestions in one method. Separating them further needs the use-case extraction from Problem 2.

**Why accepted / revisit when:** same as Problem 2.

#### ✅ Problem 7 — UI-facing strings in backend code — fixed in #130

Tray tooltips, the tray menu and notifications, two API errors and the default name of an unnamed meeting were hardcoded (Czech or English) outside `i18n.py`. They now come from `i18n.current_strings()`, which reads `ui_language` from config for backend code without a page. The Settings tab ids are English (`general`/`audio`/`tools`; the old Czech hashes still work). `tests/test_i18n.py` fails on Czech text in `app/`, `static/` or `templates/` outside `i18n.py`.

### 2.3 What a Hexagonal Refactor Would Look Like

```mermaid
graph TD
    subgraph core["CORE DOMAIN"]
        job["Job entity<br/>state machine"]
        uc["Use cases<br/>StartRecording · StopRecording<br/>ProcessJob · GenerateNotesLater · ManageGlossary"]
        exc["Domain exceptions + error codes ✓"]
    end

    subgraph outports["OUTBOUND PORTS — interfaces owned by core"]
        p1["JobRepository"]
        p2["AudioCapturePort"]
        p3["TranscriptionPort"]
        p4["NoteGenerationPort"]
        p5["VaultPort"]
        p6["ConfigPort"]
        p7["CredentialPort"]
    end

    subgraph outadapters["OUTBOUND ADAPTERS"]
        a1["SQLiteJobRepository<br/>queue.py"]
        a2["WASAPIRecorder<br/>recorder.py"]
        a3["FasterWhisperTranscriber<br/>transcription/local.py"]
        a4["Anthropic / OpenAI / Mistral<br/>llm/*_provider.py"]
        a5["MarkdownVaultWriter<br/>notes.py · glossary.py"]
        a6["ConfigFileProvider<br/>config.py"]
        a7["WindowsCredentialStore<br/>keyring"]
    end

    subgraph inadapters["INBOUND ADAPTERS"]
        i1["Flask Blueprints<br/>routes/ ✓"]
        i2["WorkerAdapter<br/>worker.py — polling loop"]
        i3["TrayAdapter<br/>tray.py ✓"]
    end

    core --> outports
    outports -.->|"implemented by"| outadapters
    inadapters -.->|"drives"| core
```

### 2.4 History — Refactor R1 (2026-05-25)

- **R1-1:** `RecordingService` extracted from `server.py`; `tests/test_recording_service.py` added.
- **R1-2:** Callable type aliases for `transcription/` and `llm/` plus contract conformance tests.
- **R1-3:** `Worker(config_loader=...)` injection plus worker injection tests.

The test count after R1 was 299. Later structural changes are recorded in CLAUDE.md's status section and the PR history: Blueprint split (#18), streamed recording and salvage (#52), error codes (#45), retry backoff (#91), transcript-only mode (#82) and meeting/notes language (#116).
