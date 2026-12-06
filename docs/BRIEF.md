# FuseMark — Product Brief

**Version:** 1.2 in progress (v1.1.0 released 2026-08-03)  
**Last updated:** 2026-12-06

This brief describes the app as it is on `main`. Feature PRs that change behaviour, the UI, settings or the data model update it in the same PR. Planned work lives in GitHub milestones and issues, not here.

---

## Problem

Existing meeting-notes tools (Granola.ai, Otter.ai, etc.) either don't support Czech well, send audio to the cloud, or are too expensive. The goal is a minimal, working tool that runs locally, understands Czech, and fits into an existing notes workflow.

---

## What It Is

A local Windows 11 desktop app that records meeting audio, transcribes it locally with faster-whisper, and writes the transcript, and optionally AI-generated structured notes, into a Markdown vault (Obsidian, Logseq, or any Markdown app). Inspired by Granola.ai, tailored to Czech and a personal workflow. Distributed as an Inno Setup installer from GitHub Releases (unsigned so far).

---

## User

Single user (with potential to share with friends). ASUS ExpertBook laptop, Windows 11 Pro, ~8–12 hours of meetings per week (Teams, Zoom, browser calls). Frequent Bluetooth headset use. Frequent back-to-back meetings.

---

## Core Principles

- **Audio never leaves the machine.** With AI notes on, only the text transcript (plus scratch notes, context and glossary) goes to the chosen LLM provider. In transcript-only mode nothing leaves the machine at all.
- **No real-time transcription.** Processing runs in the background, independent of recording.
- **Minimal friction.** Tray icon; two clicks to start recording.
- **Czech-first, not Czech-only.** The meeting language (what Whisper listens for) and the notes language (what the notes are written in) are set separately; both default to Czech, and the meeting language can be changed per meeting.
- **Cheap to run.** Transcription is free and local; notes cost cents per month (see Cost Estimate), and nothing in transcript-only mode.
- **Never lose a meeting.** Recordings stream to disk, crashes are salvaged at the next start, failed jobs keep their audio and can be retried.

---

## Architecture

```
Audio capture (WASAPI loopback + mic, separate streams)
        ↓
  Two partial WAV files on disk (recordings/.partial/) — salvaged after a crash
        ↓  stop: ffmpeg mixes → .mp3 (failed mix keeps the WAVs, Retry re-mixes)
  Job queue (SQLite, persistent)
        ↓
  faster-whisper (local, CPU, meeting language, glossary as initial_prompt)
        ↓
  Transcript → {vault}/FuseMark/Transcripts/   (+ scratch notes under "My notes")
        ↓  only if "Generate AI notes" is on for this meeting
  Transcript + scratch notes + context + glossary + vault template
        ↓
  Anthropic / OpenAI / Mistral API (configurable)
        ↓
  Note → {vault}/FuseMark/Meetings/{folder}/
        ↓  optional
  Glossary term suggestions → approved in the UI → {vault}/FuseMark/Glossary.md
```

| Layer | Technology |
|---|---|
| Audio capture | Python + `pyaudiowpatch` (WASAPI loopback + mic, separate streams, streamed to disk) |
| Audio mixing | ffmpeg (bundled with the installer; must be on PATH when running from source) |
| Transcription | `faster-whisper`, local, CPU: `large-v3-turbo` (default) or `large-v3` |
| Note generation | Claude Haiku 4.5 / OpenAI GPT-4o mini / Mistral Small (configurable) |
| UI | Flask (8 Blueprints in `app/routes/`) + HTML/JS, shown in a `pywebview` (WebView2) window |
| System integration | `pystray` tray icon; Windows Run-key autostart |
| Job queue | SQLite (`sqlite3`, WAL mode, additive column migrations) |
| API key storage | Windows Credential Manager (`keyring`) |
| Glossary | Markdown table at `{vault}/FuseMark/Glossary.md` |
| Prompts | Bundled defaults, user-overridable in `%APPDATA%\FuseMark\prompts\` |
| Output | Markdown files in the vault |
| i18n | English / Czech UI |
| Packaging | PyInstaller (onedir) + Inno Setup installer; GitHub Actions CI and release build |

Data locations: config, `jobs.db`, recordings and logs in `%APPDATA%\FuseMark\`; Whisper models in `%LOCALAPPDATA%\FuseMark\models\`.

---

## Back-to-Back Meetings — Decoupled Pipeline

Recording and processing are fully decoupled. When recording stops, the audio is saved and a job is queued; the app is immediately ready for the next meeting.

```
Meeting 1 ends → job saved to SQLite → IMMEDIATELY ready to record
Meeting 2 starts → recording in parallel
Background worker → processes Meeting 1 (Whisper → LLM)
Meeting 2 ends → second job queued
Background worker → processes Meeting 2
```

The worker runs two tracks in parallel: an **audio track** (transcribe, then save the transcript and optionally generate notes) and an **import track** (pasted/uploaded transcripts, generate notes only), so an imported transcript never waits behind a long transcription.

**Job states:** `recording → queued → transcribing → generating → done / error`. Transcript-only jobs go `transcribing → done` without `generating`.

**Failures:**
- Temporary LLM problems (rate limit, overload, 5xx, network) and a missing vault folder are retried automatically with growing delays (30 s, 2, 5, 15, 30 min; ~52 min total). Waiting jobs don't block the queue.
- Permanent problems (rejected key, bad request, note cut off at the token limit, empty transcript, failed transcription) fail at once.
- Every failure stores an error code; the UI shows a plain-language explanation and a button to the fixing Settings tab. Retry is always available, and resets the retry count.

On app restart, interrupted jobs are resumed, and a recording cut off by a crash is salvaged from its partial WAVs (or marked as error if nothing could be recovered).

---

## Bluetooth Headset

Audio is captured as **two separate streams**:
- System audio — WASAPI loopback from the selected (or default) output device
- Microphone — separate input stream

The streams are mixed in software by ffmpeg. Device selection is configurable in Settings. Windows still switches a BT headset to HSP/HFP when the mic opens; that is an OS limitation and acceptable for transcription quality.

---

## Glossary

A Markdown table at `{vault}/FuseMark/Glossary.md`, editable in the notes app (or any editor). Columns: term, aliases, context, type. Other content in the file (frontmatter, notes, extra columns) is preserved when FuseMark appends rows.

```markdown
| Term | Aliases | Context | Type |
|------|---------|---------|------|
| Jira | Yira, Džira | project management tool | product |
| PR | pé er, pull request | git pull request | abbreviation |
```

**Usage:**
- Whisper: terms + aliases → `initial_prompt` (spelling hints)
- LLM: the structured glossary → system prompt (correct terms in the notes)

**Suggestions after each meeting** (toggle in Settings, on by default; only when AI notes are generated):
- The LLM proposes up to 5 unusual terms from the transcript (one extra API call per job)
- The job card lists them with checkboxes; the user adds the approved ones or dismisses them
- Added rows are deduplicated against existing terms and aliases

---

## Note Templates

- **Built-in template** (`app/prompt_defaults/note_template.md`): frontmatter (`date`, `type: meeting`, `tags`) and sections Participants / Context / Summary / Decisions / Action Items / Notes.
- **Vault templates**: any `.md` file in `{vault}/FuseMark/Templates/` can be picked per meeting or as the Settings default. It may contain a `<!-- fusemark:prompt … -->` block with extra instructions for the LLM, which is removed from the template and appended to the system prompt. See `docs/template_example.md`.
- **Prompts** (`note_system.txt`, `note_template.md`, `term_suggestion.txt`) can be overridden by files in `%APPDATA%\FuseMark\prompts\` ("Open prompts folder" in Settings → Tools); an invalid override is reported in Settings instead of failing silently.

The transcript is saved as its own file in `{vault}/FuseMark/Transcripts/`, not embedded in the note.

---

## User Flow

1. **Open the window**: tray left-click (or tray → Open).
2. **Fill in the recorder**: meeting label (the date is added automatically), vault folder, template, meeting language, and the **Generate AI notes** checkbox (default from Settings). With the box unticked, folder and template are greyed out and a 🔒 appears next to the checkbox ("Stays on this computer" on hover/focus).
3. **Start recording**: the tray icon turns red, the timer runs, the level meter shows live mic/system levels and warns if the mic has been silent for 10 s. The scratch pad is available.
4. **During the meeting**: optionally jot rough notes in the scratch pad.
5. **Stop**: audio is mixed to mp3, the job is queued, and **the app is immediately ready for the next meeting**. Start/stop also work from the tray; a failure shows a toast instead of flipping the state.
6. **Jobs panel**: every job's status, progress and ETA. While a job is still queued, add context (participants, project, goal) for the notes.
7. **Done**:
   - **Open note** / **Transcript** buttons open the files in Obsidian (`obsidian://`) or the default Markdown app.
   - A transcript-only job can be upgraded later with **Generate notes**.
   - Glossary suggestions can be approved or dismissed.
   - **Keep recording** / **Delete recording** decides the mp3 (only shown while it exists).
8. **Remove from queue**: removes the job; optional tick boxes also send the note, transcript and/or recording to the Recycle Bin.

**Imports** (jobs panel):
- **Import transcript**: paste or upload a transcript → notes are generated on the import track.
- **Import audio**: upload a recording → handled like a recorded meeting, with the same Generate AI notes checkbox and meeting language.

---

## UI — Screens and Panels

**Tray icon:**
- Grey = idle, red = recording, blue = transcribing
- Left-click opens the window; right-click: Start/Stop Recording, Open, Quit
- Menu, tooltips ("Recording", "Transcribing: …") and notifications follow the interface language
- Closing the window hides it to the tray; only tray → Quit exits

**Main window:**

**A) Recorder** (top)
- Meeting label, folder, template, meeting language, Generate AI notes
- Level meter + mic-silence warning, timer, Start/Stop button
- Scratch pad
- Update banner when a newer release exists

**B) Jobs panel**
- Collapsible job cards: done collapsed (with a hint such as "glossary: 3 · recording"), errors expanded
- Outcome labels 📝 Note / 📄 Transcript and plan hints "→ transcript only" / "→ then notes"
- Progress bar + ETA while transcribing; "Retrying in 2 min (attempt 2/5)" while waiting on a retry
- Errors: plain-language explanation, button to the fixing Settings tab, raw message under Details
- Actions: Open note / Transcript, Generate notes, Retry, Keep/Delete recording, context, glossary suggestions, Remove from queue
- Footer: total size of stored recordings; Import transcript / Import audio; Clear history

**C) Settings** (tabs)
- **General**: interface language (en/cs), autostart, update check (current version, last checked, Check now), re-run setup wizard
- **Data**: vault path, recordings size, auto-delete after processing, max recordings size (GB), delete processed recordings
- **Audio**: output (loopback) and input devices, side by side
- **AI** (`#llm`): a 2×2 grid, output mode | meeting language on top, LLM provider | notes language ("same as meeting" or a fixed language) below, so transcript-only mode hides just the second row; default template; Whisper model table with per-model download badge and progress; API key for the active provider with Save and Test
- **Tools**: open glossary, glossary-suggestions toggle, open prompts folder + prompt status, log level, open log

Hints sit behind ⓘ tooltips next to field labels.

**First-run wizard** (shown until setup is complete; can be re-run from Settings). Shared steps come first, then the mode, then only what the mode needs (#126):

| Transcript + AI notes (6 steps) | Transcript only (5 steps) |
|---|---|
| 1 Welcome | 1 Welcome |
| 2 Audio devices + 5 s test recording | 2 Audio devices + 5 s test recording |
| 3 How should FuseMark work? (mode) | 3 How should FuseMark work? (mode) |
| 4 Whisper model + meeting language | 4 Whisper model + meeting language |
| 5 AI provider, API key (Test connection), notes language | — |
| 6 Output folder | 5 Output folder |

- **Language:** a fresh install (no `config.json` yet) starts in the Windows display language: Czech Windows → Czech, anything else → English. The default meeting language follows the same guess. The welcome step has an **English | Čeština** switch that saves the choice and reloads the page. During setup the meeting language follows the switch too, and the model step shows it to confirm. The switch shows on the welcome step only, so the reload can't lose anything typed on later steps.
- **Test recording** (audio step): 5 s with the devices currently selected on the page (they aren't saved until Done), mixed by ffmpeg like a real meeting and played back in the page. A hint asks the user to play some audio and speak, so both streams can be heard. While it records, a countdown and two live level bars (system audio, microphone) show both streams respond (#141). Only the latest test file is kept, and all are deleted when the wizard completes. One test at a time; it refuses up front without ffmpeg or while a meeting records, with translated messages.
- The step counter and Back/Next follow the chosen path; changing the mode on step 3 updates the counter.
- The model download doesn't block: it starts on Next from the model step (or with Download) and runs in the background. Only Done on the last step waits for it, with the progress shown there.
- There is no "Skip": AI notes can't be turned on without a key. On a re-run, a key already in Credential Manager counts, and the field can stay empty. `/wizard/complete` refuses notes on without a key (400), so the check doesn't rely on the page alone.
- Transcript only leaves the stored provider and notes language untouched.

---

## Vault Structure

```
Vault/
└── FuseMark/
    ├── Meetings/
    │   ├── ProjectX/
    │   │   └── 2026-03-10 Kickoff.md
    │   ├── 1on1/
    │   │   └── 2026-03-12 Petr.md
    │   └── Other/
    │       └── 2026-03-14 Standup.md
    ├── Transcripts/
    │   └── 2026-03-10 Kickoff.md
    ├── Templates/          (optional vault templates)
    └── Glossary.md
```

A meeting without a name is saved as `Meeting` / `Porada`, following the interface language. A same-day, same-label collision from another job gets a ` (2)` suffix; a retry of the same job overwrites its own earlier output.

---

## Job Queue — Data Model

`jobs` table in `%APPDATA%\FuseMark\jobs.db`. Columns added after the first release are created by migrations in `queue.init_db()`.

```sql
CREATE TABLE jobs (
  id               TEXT PRIMARY KEY,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  label            TEXT,
  folder           TEXT,
  template         TEXT,              -- vault template file name ('' = built-in)
  meeting_date     TEXT,
  recording_path   TEXT,
  audio_path       TEXT,              -- mixed .mp3; NULL once deleted
  scratch_notes    TEXT,
  extra_context    TEXT,              -- user-entered context only
  status           TEXT NOT NULL,     -- recording/queued/transcribing/generating/done/error
  transcript       TEXT,
  transcript_path  TEXT,
  output_note_path TEXT,
  glossary_terms   TEXT,              -- JSON array of suggested terms
  keep_audio       INTEGER,           -- NULL=undecided, 1=keep, 0=delete
  error_message    TEXT,
  progress         INTEGER,           -- transcription progress, %
  eta              INTEGER,           -- transcription ETA, seconds
  retry_count      INTEGER NOT NULL DEFAULT 0,
  next_attempt_at  TEXT,              -- automatic retry not before this time
  error_code       TEXT,              -- see app/error_codes.py
  generate_notes   INTEGER NOT NULL DEFAULT 1,  -- 0 = transcript only
  meeting_language TEXT               -- per-meeting override; NULL = Settings
);
```

---

## API Key

Stored in **Windows Credential Manager** via `keyring`, one entry per provider (`FuseMark-Anthropic`, `FuseMark-OpenAI`, `FuseMark-Mistral`). Entered in the wizard or Settings; never written to a file or to code. Not needed in transcript-only mode.

---

## Security and Privacy

- The Flask server listens on localhost only; every request's `Host` and `Origin` are checked (DNS rebinding and CSRF).
- Paths from the UI or database are confined: folder names and template names are reduced to a base name, and files are opened or recycled only if they are inside the vault.
- No CDN or web fonts: Inter is bundled. The only outgoing connections are the chosen LLM provider (AI notes only), the GitHub releases API (update check, can be turned off) and Hugging Face (model download).
- See `docs/PRIVACY_POLICY.md`.

---

## Cost Estimate

Assumes ~43 h of meetings per month and a Czech transcript of ~15k tokens per hour. Each job with AI notes sends the transcript once for the notes and once more for glossary suggestions (if on), so roughly 1.4M input and 0.1M output tokens per month.

| | Monthly |
|---|---|
| faster-whisper (transcription) | $0 (local) |
| Transcript-only mode | $0 |
| Claude Haiku 4.5 ($1 / $5 per M tokens) | ~$2 (~$1 with glossary suggestions off) |
| GPT-4o mini / Mistral Small | well under $0.50 |

Provider prices change; last checked 2026-12-06 for Claude. Treat the other providers' figures as rough.

---

## Future Considerations

**Voxtral / EU hosting:** If the project grows toward multi-user or SaaS, consider replacing the Whisper + LLM pipeline with [Voxtral](https://huggingface.co/mistralai/Voxtral-Small-24B-2507) hosted in the EU. Voxtral (Mistral AI, France) does transcription and note generation in one model call and falls under EU/GDPR jurisdiction. It needs serious GPU resources (~55 GB VRAM for 24B; the Mini 3B needs ~9.5 GB).

Other ideas (e.g. Parakeet STT, #108) are tracked as GitHub issues.

---

## Deliberately Out of Scope

- Live transcription
- Speaker diarization (who said what), a possible future addition
- Mobile access
- Sync or cloud backup
- macOS / Linux (WASAPI loopback is Windows-only)
