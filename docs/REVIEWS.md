# FuseMark — Technical Reviews

Consolidated review log, newest first. One file for all reviews — do not create new per-review files; append here.

| Date | Version | Scope | Findings filed as |
|---|---|---|---|
| [2027-01-01](#review-2027-01-01) | v1.1.0 + unreleased v1.2 work on `main` | Monthly review: code changed since 2026-12-04, plus audit of earlier reviews | #168–#171 |
| [2026-12-04](#review-2026-12-04) | v1.1.0 | Full application review + audit of earlier reviews for unfiled items | #88–#106 |
| [2026-08-02](#glossary-workflows-verification-2026-08-02) | v1.1 (unreleased) | Glossary workflows end-to-end (#35) | 2 bugs, fixed in the same pass — no new issues filed |
| [2026-07-10](#review-2026-07-10) | v1.0.1 | Full application review | #51–#60, comments on #44/#35 |
| [2026-07-04](#review-2026-07-04) | v1.0.0 | Full codebase: security / technical / privacy / enhancements | #36–#45 |

---

# Review: 2027-01-01

**Reviewer:** Claude (Opus 5.5), scheduled monthly review
**Scope:** The code changed since the 2026-12-04 review (the #88–#100 fixes, #45 jobs panel, #82 transcript-only mode, #116 meeting/notes language, #126–#130 and #141 wizard and i18n work), then a pass over what earlier reviews didn't cover, and an audit of the earlier findings.
**Posture:** Report only. No application code was changed.

Version reviewed: v1.1.0 (`app/version.py`), `main` at `50f6246`. Since 2026-12-06 only dependency bumps and CI changes have landed (#155–#161).

Findings filed as GitHub issues on 2027-01-01, all in the v1.2 milestone: H1→[#168](https://github.com/kjarkovska/fusemark/issues/168), M1→[#169](https://github.com/kjarkovska/fusemark/issues/169), M2→[#170](https://github.com/kjarkovska/fusemark/issues/170), L1→[#171](https://github.com/kjarkovska/fusemark/issues/171).

## TL;DR

The December fixes hold up. The #88 raw-audio fix, the #91 backoff, the #89 in-place glossary append, the #45 open/remove routes (vault-only, Recycle Bin) and the wizard rework all do what their PRs say, and the Host/Origin guard and path guards are still in place.

The one finding that needs fixing first is another way to lose audio:

- **H1 (data loss):** "Clear history" removes `error` jobs as well as `done` ones, with no confirmation. Their files become orphans: a recording the user chose to keep, or an error job's mp3, is then deleted by "Delete processed recordings", and the raw audio of a failed mix (#88) is deleted at the next startup.

The two medium findings are user content in the vault and the scratch pad: "Generate notes" rewrites an edited transcript file (M1), and scratch notes are lost when a recording is stopped from the tray, then attached to the next meeting (M2).

H1 and M1 were reproduced with throwaway tests against the real queue, routes, worker and salvage code. The tests were not committed. M2 was confirmed by tracing the JS paths.

## 1. High

### H1 — "Clear history" orphans kept and error-job recordings, which are then deleted permanently → [#168](https://github.com/kjarkovska/fusemark/issues/168)
`clearCompleted()` in `app.js` calls `DELETE /jobs` without a confirmation, and `queue.clear_completed()` deletes every `done` and `error` row. `server.cleanup_recordings()` treats any mp3 without a job as an orphan, and `salvage_interrupted_recordings()` discards partial WAVs without a job. So: (1) a `keep_audio=1` recording survives "Delete processed recordings" only until history is cleared; (2) an error job's mp3 loses its Retry button and is deleted on the next cleanup; (3) the raw partials of a failed mix are deleted at the next start. This brings back #88 through a normal UI action. "Remove from queue" on an `audio_convert` job does the same to its partials, and its popup offers no audio checkbox, because `has_audio` is false. Fix: clear only `done` jobs and ask first; keep kept recordings out of orphan cleanup; recycle the partials instead of unlinking them.

## 2. Medium

### M1 — "Generate notes" and retries overwrite the transcript file in the vault → [#169](https://github.com/kjarkovska/fusemark/issues/169)
`_generate()` always calls `_save_job_transcript()`, which writes `existing_path` with `"w"` from `jobs.transcript`. Someone who edits a transcript-only job's transcript (#82) and then presses "Generate notes" loses their edits, and the note is generated from the old text. Automatic retries and a manual Retry overwrite the file the same way. Fix: write the transcript file once per job.

### M2 — Scratch notes lost on a tray stop, then attached to the next meeting → [#170](https://github.com/kjarkovska/fusemark/issues/170)
The scratch pad reaches the server only in the body of the window's own `POST /stop`. After a tray stop (or a quit), `syncRecordingState()` → `leaveRecordingUI()` hides the pad without clearing it. The notes never reach the job, and the next recording stopped from the window sends them as that job's `scratch_notes`. They end up in the wrong transcript file and the wrong LLM prompt. Fix: save the pad to the job while recording, and clear it once the server has it.

## 3. Low

- **L1 — Switching Whisper models keeps the old one loaded** → [#171](https://github.com/kjarkovska/fusemark/issues/171). `transcription/local.py` `MODEL_CACHE` is keyed on model and directory and never evicted, so switching between turbo and large-v3 keeps both in RAM until the app restarts.

## 4. Audit of earlier reviews

2026-12-04 findings:

| Item | Issue | Status on 2027-01-01 |
|---|---|---|
| H1 — failed ffmpeg mix deletes raw audio | #88 | Fixed (#109). Partials are kept, and Retry and startup salvage re-mix them. See H1 above for a new path that still deletes them. |
| M1 — glossary approve wipes user edits | #89 | Fixed (#113): rows are appended in place, the write is atomic, and an unexpected header gets a 409. |
| M2 — glossary biases only the first ~30 s | #90 | Open. `hotwords=` was reverted (#115) because Whisper recited glossary terms. `initial_prompt` only, as before. |
| M3 — 4xx retried, no backoff | #91 | Fixed (#112): `LLMRequestError`, `RETRY_DELAYS`, `next_attempt_at`. |
| M4 — tray shows recording after a failed start | #92 | Fixed (#110). |
| M5 — empty transcript sent to the LLM | #93 | Fixed (#111): `NO_SPEECH` error, no LLM call. |
| M6 — large-v3 silently reverted | #94 | Fixed (#111). |
| L1 — imported non-mp3 never cleaned or counted | #95 | Open, still present: `_enforce_size_limit()` and `cleanup_recordings()` still glob `*.mp3` only. |
| L2 — hard-coded LLM model IDs | #96 | Closed as superseded by #133, which is open. `MODEL` constants are unchanged. |
| L3 — partial WAVs over 4 GB | #97 | Open, still unverified. |
| L4 — port 5000 hard-coded, fixed 0.8 s wait | #98 | Open, still present (`main.py`). |
| L5 — wizard writes skip `cfg.lock()` | #99 | Fixed (#111). `/wizard/complete`, `/wizard/ui-language` and `/wizard/reset` all hold the lock. |
| T4 — unvalidated casts | #100 | Fixed (#111): `parse_device_index()`, `max_recordings_gb` check. |
| S4 — transcript not delimited in prompts | #101 | Open. |
| U4 — meeting date and new folder in the recording flow | #102 | Open, no milestone. |
| B1–B4 — ideas | #103–#106 | Open, no milestone. |

Findings from 2026-07-04 and 2026-07-10 were confirmed closed in the 2026-12-04 audit, and none has come back. No earlier finding was found unfiled.

## 5. Checked and fine

- **#88 fix:** `Recorder.save()` deletes the partials only after ffmpeg succeeds; `Recorder.stop()` releases each stream and handle on its own; `RecordingService.stop()` never discards; `partials_are_salvageable()` is used by both startup salvage and `cleanup_recordings()`; `start()` refuses to record without ffmpeg.
- **#45 routes:** `/jobs/<id>/open` and `DELETE /jobs/<id>` act only on stored paths, checked with `realpath` plus `commonpath` against the vault or the recordings directory, and recycle rather than unlink. Job cards escape every interpolated value with `esc()`.
- **#91 retry scheduling:** `_is_due()` never blocks a fresh or manually retried job, and an unreadable timestamp doesn't block either.
- **#89 glossary:** in-place append keeps CRLF, frontmatter and extra columns; the route re-reads suggestions from the DB, so the browser can't inject terms.
- **Wizard:** the test recording holds a single-flight lock, refuses while a real recording runs or ffmpeg is missing, and cleans up on failure; `/wizard/complete` validates provider and devices.
- **Security:** the Host/Origin `before_request` guard covers every blueprint; an `Origin: null` is rejected; `load_template()`, `save_note()` and wizard playback keep their path guards; keys stay in keyring only.
- **Privacy:** transcript-only jobs make no LLM call, glossary suggestions included.

## Appendix — What was reviewed

- Read in full: `worker.py`, `recording_service.py`, `recorder.py`, `routes/jobs.py`, `routes/wizard.py`, `routes/settings_api.py`, `routes/recording.py`, `notes.py`, `glossary.py`, `config.py`, `transcription/local.py`, `main.py`, and the relevant parts of `server.py`, `queue.py`, `llm/__init__.py`, `utils.py`. In `static/app.js`: recording and sync, the job card renderer, remove/open/generate-notes handlers, and every `innerHTML` in `app.js` and the templates.
- `git log` since 2026-12-04; all 300 issues checked for duplicates before filing.
- **Test run (Linux sandbox, so partial by design):** `pip install -r requirements.txt` fails on `pyaudiowpatch` (Windows-only). With the Windows-only packages left out, a stub `pyaudiowpatch` and `APPDATA`/`LOCALAPPDATA` pointed at temporary folders: 747 passed, 21 failed, 1 skipped, with `test_autostart`, `test_main` and `test_tray` not collected (`winreg`, `ctypes.windll`, no display). All 21 failures are Windows-only APIs (`os.startfile`, `subprocess.CREATE_NO_WINDOW`, `app.autostart`). `node --test`: 40/40 passed. `ruff check .`: clean.

---

# Review: 2026-12-04

**Reviewer:** Claude (Opus 5.5)
**Scope:** Full application review of everything not already covered by the reviews below, plus an audit of those reviews for items that were never filed or never fixed.
**Posture:** Report only. No code was changed as part of this review.

Version reviewed: v1.1.0 (`app/version.py`), `main` at `ef1c8e5`. Same day, before the review: Dependabot alerts cleared by bumping six pinned dependencies (PR #87).

Findings filed as GitHub issues on 2026-12-04: H1→[#88](https://github.com/kjarkovska/fusemark/issues/88), M1→[#89](https://github.com/kjarkovska/fusemark/issues/89), M2→[#90](https://github.com/kjarkovska/fusemark/issues/90), M3→[#91](https://github.com/kjarkovska/fusemark/issues/91), M4→[#92](https://github.com/kjarkovska/fusemark/issues/92), M5→[#93](https://github.com/kjarkovska/fusemark/issues/93), M6→[#94](https://github.com/kjarkovska/fusemark/issues/94), L1→[#95](https://github.com/kjarkovska/fusemark/issues/95), L2→[#96](https://github.com/kjarkovska/fusemark/issues/96), L3→[#97](https://github.com/kjarkovska/fusemark/issues/97), L4→[#98](https://github.com/kjarkovska/fusemark/issues/98), L5→[#99](https://github.com/kjarkovska/fusemark/issues/99). Carried over from 2026-07-04: T4→[#100](https://github.com/kjarkovska/fusemark/issues/100), S4→[#101](https://github.com/kjarkovska/fusemark/issues/101), U4→[#102](https://github.com/kjarkovska/fusemark/issues/102), B1–B4→[#103](https://github.com/kjarkovska/fusemark/issues/103)–[#106](https://github.com/kjarkovska/fusemark/issues/106), T5 folded into #95. All review findings are in the v1.2 milestone; B1–B4 have no milestone.

## TL;DR

The v1.0.2 and v1.1 work holds up: the recorder streams to disk, salvage after a crash works, the template and glossary loops are wired end to end, and the security guards from 2026-07-04 are intact. 545 tests pass.

One finding needs fixing before anything else:

- **H1 (data loss):** if the ffmpeg mix fails when a recording stops, the raw audio is deleted anyway, so the whole meeting is lost. ffmpeg being missing is enough to trigger it, and the app still allows recording without ffmpeg.

The medium findings are mostly about quiet quality loss: the glossary hardly affects transcription (M2), silent recordings still produce an invented note (M5), and errors that can never succeed are retried while the ones that could succeed are given up on too quickly (M3).

## 1. High

### H1 — A failed ffmpeg mix permanently deletes the meeting's raw audio → [#88](https://github.com/kjarkovska/fusemark/issues/88)
`Recorder.save()` deletes the partial WAVs in a `finally:` block, so they go even when ffmpeg fails, and `RecordingService.stop()`'s error path calls `r.discard()` as well. Triggers: ffmpeg missing (startup only logs it), disk full during a long meeting, ffmpeg crash. Retry then fails with "Job has no audio_path", and startup salvage only looks at jobs still in `recording`. Related: `Recorder.stop()` stops at the first exception, so a stream that fails to stop leaves the other handles open. Fix: delete the partials only after a successful mix, keep failed jobs salvageable, make `stop()` best-effort per resource, and refuse to record without ffmpeg.

## 2. Medium

### M1 — Approving a glossary suggestion wipes user edits in `Glossary.md` → [#89](https://github.com/kjarkovska/fusemark/issues/89)
`glossary._save()` rewrites the file from the parsed table alone. Notes, frontmatter or extra columns the user added in their vault are deleted on the first approve click (reachable since v1.1, #44). The write is also non-atomic.

### M2 — The glossary only biases the first ~30 s of transcription → [#90](https://github.com/kjarkovska/fusemark/issues/90)
Checked against the installed faster-whisper source: `initial_prompt` only seeds the first window. Later windows are prompted with the last ~223 tokens of decoded text, and a long glossary is cut from the front to the same budget. faster-whisper's `hotwords=` applies to every window. Note: the 2026-08-02 verification marked "Whisper `initial_prompt`" as wired correctly — it is wired, but the mechanism itself is weak.

### M3 — Permanent LLM errors are retried; temporary ones are given up on too fast → [#91](https://github.com/kjarkovska/fusemark/issues/91)
Anthropic/OpenAI map every `APIStatusError` (including 400 prompt-too-long, 403, 404 model-retired) to `LLMTransientError`. The 5 retries are spaced by the 5 s poll interval, so they are all spent within about 30 s — too short for a provider outage. A missing `vault_path` uses the same budget, despite the worker docstring saying it retries until configured.

### M4 — Tray shows "recording" even when starting failed → [#92](https://github.com/kjarkovska/fusemark/issues/92)
`TrayIcon._start()` sets the recording state after calling `_on_start()` without checking the result. Related to #80.

### M5 — Empty transcript still goes to the LLM → [#93](https://github.com/kjarkovska/fusemark/issues/93)
A silent recording (dead mic, wrong device) produces an empty transcript. The worker still makes the paid call, and the model invents a note from the label and template.

### M6 — Choosing `large-v3` is silently reverted → [#94](https://github.com/kjarkovska/fusemark/issues/94)
`config.load()` rewrites `large-v3` to `large-v3-turbo` (a leftover Phase 1 migration, locked in by a test), while Settings offers `large-v3` and its 3.1 GB download.

## 3. Low

- **L1 — Imported non-mp3 audio is never cleaned up or counted** → [#95](https://github.com/kjarkovska/fusemark/issues/95). Size cap, Settings size figure and "Delete processed" all glob `*.mp3`. Also carries T5 from 2026-07-04.
- **L2 — LLM model IDs are hard-coded** → [#96](https://github.com/kjarkovska/fusemark/issues/96). A retired model breaks every job until a new release.
- **L3 — Partial WAVs over 4 GB** → [#97](https://github.com/kjarkovska/fusemark/issues/97). WAV sizes are 32-bit; the system partial passes 4 GB after ~6.2 h at 48 kHz or ~1.5 h at 192 kHz. Whether ffmpeg still reads the result is unverified.
- **L4 — Port 5000 hard-coded, startup waits a fixed 0.8 s** → [#98](https://github.com/kjarkovska/fusemark/issues/98). A port conflict fails silently.
- **L5 — Wizard config writes skip `cfg.lock()`** → [#99](https://github.com/kjarkovska/fusemark/issues/99).

## 4. Audit of earlier reviews

Every finding from 2026-07-04 and 2026-07-10 that was filed has been fixed and closed, except #45 (U5/U6), which is still open in v1.2. Items that were never filed and are still unresolved, now filed:

| Earlier item | Status on 2026-12-04 | Now tracked as |
|---|---|---|
| S4 — prompt injection from transcripts (2026-07-04) | Still present: transcript is not delimited in prompts | [#101](https://github.com/kjarkovska/fusemark/issues/101) |
| T4 — unvalidated casts in `/settings/save` (2026-07-04) | Still present, also in `/wizard/complete` | [#100](https://github.com/kjarkovska/fusemark/issues/100) |
| T5 — `_enforce_size_limit` re-globs per iteration (2026-07-04) | Still present | folded into [#95](https://github.com/kjarkovska/fusemark/issues/95) |
| U4 — meeting date + new folder in the recording flow (2026-07-04) | Still missing (import modals only) | [#102](https://github.com/kjarkovska/fusemark/issues/102) |
| B1–B4 — bigger bets (2026-07-04) | Ideas, unstarted | [#103](https://github.com/kjarkovska/fusemark/issues/103)–[#106](https://github.com/kjarkovska/fusemark/issues/106), no milestone |

## 5. Checked and fine

Job-panel HTML escaping, Host/Origin guard, path-traversal guards (`folder`, template name, wizard playback), prompt placeholder substitution (#31), the recorder's thread locking, config atomic writes, retry-count reset, same-name note uniquifying.

## Appendix — What was reviewed

- All of `app/` except `i18n.py` and `autostart.py` (unchanged since the last review), with the new v1.1 code read in full: `recorder.py` streaming + salvage, `recording_service.py`, `routes/*`, `glossary.py`, `prompts.py`, `notes.py` template block.
- Frontend: `static/app.js` interpolations checked for unescaped values.
- Library behavior checked in the installed source: faster-whisper prompt handling, stdlib `wave` header patching.
- Tests: 545 passed, ruff clean (run the same day during PR #87).

---

# Glossary workflows verification: 2026-08-02

**Reviewer:** Claude (Sonnet 5)
**Scope:** #35 — verify each of the five glossary flows the issue lists, end-to-end. Not a full application review.
**Posture:** Fix-in-place. Two real bugs found; both fixed in the same PR (`fix/glossary-core-hardening`) rather than filed as follow-up issues, since `app/glossary.py` `add_terms()` had zero production callers at the time — the last risk-free moment to change its behavior before #44 gives it its first caller.

| Flow | Status | Covered by |
|---|---|---|
| Adding terms (`add_terms()`) | ✅ now hardened | `tests/test_glossary.py` (32 tests) |
| Whisper `initial_prompt` | ✅ already wired correctly | `tests/test_transcription.py::test_transcribe_local_glossary_used_as_initial_prompt` |
| LLM suggesting new terms | ⏸ deferred to #44 | worker computes + stores `jobs.glossary_terms`; nothing surfaces it yet |
| Approving/adding terms | ⏸ deferred to #44 | `add_terms()` itself is now hardened and ready for its first caller |
| Opening the glossary (`open_glossary()`) | ✅ already covered | `tests/test_glossary.py` (Obsidian URI + default-handler + no-vault paths) |

## Bugs found and fixed

1. **Unescaped pipe/newline corrupted the Markdown table.** `_terms_to_table_lines()` wrote cell values raw, so a `|` in `context` (e.g. an LLM-suggested description like "tracker | issues") produced an extra column that `_parse_table()` then mis-parsed on the next load, and an embedded newline broke one logical row across two physical lines. Fixed with `_escape_cell()`/`_unescape_cell()` — backslash-escaping `\` and `|`, collapsing embedded newlines to spaces — round-tripped through `_split_row()`'s escape-aware pipe split.
2. **`KeyError` on malformed LLM output.** `add_terms()` did `term["canonical"]` directly; a term dict from LLM JSON missing that key (or `new_terms` containing a non-dict entry) would crash the whole call. Fixed with `_normalize_term()`, which returns `None` for anything unusable and gets filtered out before it reaches the write path.

Also fixed in the same risk-free window: dedup now checks incoming canonicals against existing **aliases** too (not just canonicals), and both `canonical`/`context` are length-capped (`MAX_CANONICAL_CHARS`/`MAX_CONTEXT_CHARS`) so a runaway LLM response can't produce an unbounded table row.

**Not fixed, documented as pre-existing and out of scope:** `docs/template_example.md:23` claims vault templates go through prompt substitution — they don't (`worker.py` passes them raw as `custom_template`). Unrelated to the glossary; noted for whoever picks up #27.

---

# Review: 2026-07-10

**Reviewer:** Claude (Fable 5)
**Scope:** Full application review — functional correctness, reliability, security posture, docs consistency.
**Posture:** Report only. No code was changed as part of this review.

Version reviewed: v1.0.1 (`app/version.py`), branch `chore/pin-transitive-deps` (tip of main + dep pinning).

Findings filed as GitHub issues on 2026-07-10:
F1→[#51](https://github.com/kjarkovska/fusemark/issues/51), F2→comment on [#44](https://github.com/kjarkovska/fusemark/issues/44) (relabeled bug; cross-referenced [#35](https://github.com/kjarkovska/fusemark/issues/35)), R1→[#52](https://github.com/kjarkovska/fusemark/issues/52), R2→[#53](https://github.com/kjarkovska/fusemark/issues/53), R3→[#54](https://github.com/kjarkovska/fusemark/issues/54), R4→[#55](https://github.com/kjarkovska/fusemark/issues/55), R5→[#56](https://github.com/kjarkovska/fusemark/issues/56), R6→[#57](https://github.com/kjarkovska/fusemark/issues/57), M1→[#58](https://github.com/kjarkovska/fusemark/issues/58), M2–M5→[#59](https://github.com/kjarkovska/fusemark/issues/59), D1→[#60](https://github.com/kjarkovska/fusemark/issues/60).

## TL;DR

The app is in good shape: clean module boundaries, swappable providers, 393 passing tests (verified during this review; ruff clean), and the v1.0.1 hardening from the 2026-07-04 review (below) genuinely closed its findings — Host/Origin validation, keyring-only secrets, traversal guards, self-hosted fonts, dedicated progress columns, busy_timeout, quit-flush.

Two features are **wired up but completely dead**, and they should be fixed (or removed) first:

1. **F1 (bug):** The note-template picker — offered in the recorder, both import modals, and Settings — stores a choice that never reaches note generation. `notes.load_template()` has zero callers. Every note uses the bundled default template.
2. **F2 (bug + wasted spend):** Glossary term suggestions are computed by a **second paid LLM call on every job** and stored in the DB, but no UI or route ever reads them, and `glossary.add_terms()` (the approve step) is unreachable. Confirms the suspicion behind #35.

The single biggest architectural risk is **R1**: recordings are buffered entirely in RAM (~1.5–2 GB for a 2-hour meeting) and a crash loses all audio. Everything else is medium/low.

## 1. Dead features (functional bugs)

### F1 — [High] Selected note template is never used → [#51](https://github.com/kjarkovska/fusemark/issues/51)
**Where:** Template pickers (recorder, import modals, Settings `default_template`); `app/recording_service.py:64` and the import routes persist `jobs.template`; `app/worker.py` `_generate()`; `app/llm/*`; `app/notes.py:23` `load_template()`.

**Problem:** The choice is collected and stored but `worker._generate()` never passes `job["template"]` to `generate_notes()`, no provider accepts a template parameter, and `load_template()` — with its traversal guard and "caller falls back to built-in" docstring — has zero callers. Every note is generated from the bundled `note_template.md` (or the `%APPDATA%\FuseMark\prompts\` override) regardless of the pick. #27 (template-scoped prompt addendum) presumes this works.

**Fix:** Thread `job["template"]` → `generate_notes()` → providers; load via `load_template()` into `build_note_system()` with fallback. Or remove the pickers.

### F2 — [High] Glossary suggestions dead-end — every job pays for an invisible LLM call → [#44](https://github.com/kjarkovska/fusemark/issues/44) (comment), relates [#35](https://github.com/kjarkovska/fusemark/issues/35)
**Where:** `app/worker.py` `_generate()` → `suggest_glossary_terms()`; `jobs.glossary_terms`; `glossary.add_terms()`.

**Problem:** After every job the worker makes a second LLM call and stores the suggested terms, but no route, template, or line of `app.js` reads `glossary_terms`, and `add_terms()` has no callers — the approve/dismiss flow promised in the BRIEF is unreachable. Extra tokens + latency per meeting for output nobody can see. (The other half of the glossary loop — `build_whisper_prompt()` → Whisper `initial_prompt`, and the glossary embedded in note-generation system prompts — **is** wired correctly.)

**Fix:** Build the approve/dismiss UI (#44), or short-circuit the suggestion call behind a config flag until it exists.

## 2. Reliability

### R1 — [High] Whole recordings buffered in RAM → [#52](https://github.com/kjarkovska/fusemark/issues/52)
`app/recorder.py` accumulates all frames in memory: ~1.5–2 GB for a 2-hour meeting (48 kHz stereo int16 loopback + mono mic), with a further transient copy in `save()`'s `b"".join()`. Long/back-to-back meetings risk swap/OOM; crash mid-meeting loses all audio (recovery can only mark the job `error`). This is U2 from the 2026-07-04 review (below), never filed then. Fix: flush incrementally to temp WAVs during capture; ffmpeg step unchanged.

### R2 — [Medium] Only rate limits retry; transient network/5xx errors hard-fail → [#53](https://github.com/kjarkovska/fusemark/issues/53)
`worker._generate()` maps only `LLMRateLimitError` to `_RetryableError`. `APIConnectionError`, 500s, 529-overloaded fall through to the generic handler → immediate `status=error` on first attempt, despite the docstring's promise of automatic retry. Fix: providers raise a retryable `LLMTransientError` for connection/5xx/overloaded; keep auth/4xx hard.

### R3 — [Medium] Unguarded recording start/stop/quit failure paths → [#54](https://github.com/kjarkovska/fusemark/issues/54)
(1) `RecordingService.stop()`: if `r.save()` raises (ffmpeg failure, "Nothing was recorded"), the job strands in `recording` and `/stop` returns a raw 500 that `app.js` can't parse. (2) `main._quit()` calls `stop_recording()` unguarded — a failed flush aborts the whole quit (teardown + `os._exit` never run). (3) `Recorder.start()` leaks the open loopback stream + PyAudio instance if the mic open fails (realistic with BT headsets). Fix: try/except around save → mark job error; try/finally in `_quit()`; cleanup partial state in `start()`.

### R4 — [Medium] Manual retry doesn't reset `retry_count` → [#55](https://github.com/kjarkovska/fusemark/issues/55)
`route_job_retry` clears `error_message` but leaves `retry_count` at 5, so the next retryable failure sends the job straight back to `error` with no fresh budget. Fallout from the #47 migration. Fix: also set `retry_count=0`.

### R5 — [Medium] Same date + label silently overwrites notes and transcripts → [#56](https://github.com/kjarkovska/fusemark/issues/56)
`save_note()`/`save_transcript()` write `{date} {label}.md` with `"w"` — a second "Standup" the same day destroys the first one's note and transcript. Fix: uniquify new paths (` (2)`); let retries of the same job reuse their stored path.

### R6 — [Medium] `config.json` writes non-atomic; read-modify-write races → [#57](https://github.com/kjarkovska/fusemark/issues/57)
`config.save()` writes in place — a crash mid-write corrupts the file, and `load()` (called from `_setup_logging()`) then throws at startup: the app won't launch until the file is deleted manually. Separately, the background updater thread and settings routes do unsynchronized load→mutate→save and can drop each other's writes. Fix: temp file + `os.replace()`, a lock around mutations, and a defaults-with-backup fallback on `JSONDecodeError`.

## 3. Minor

### M1 — `max_tokens=4096` with no truncation check → [#58](https://github.com/kjarkovska/fusemark/issues/58)
All three providers cap note output at 4096 tokens and never check `stop_reason`/`finish_reason` — long meetings can get notes cut off mid-sentence, saved as if complete. Haiku 4.5 supports up to 64K output tokens. Fix: raise the cap and treat truncation as an error.

### M2 — `/jobs/<id>/audio` crashes on unknown job; allows deleting audio of queued jobs → [#59](https://github.com/kjarkovska/fusemark/issues/59)
`get_job()` → `None` → `AttributeError` → 500; and the API (unlike the UI) permits deleting audio for a still-queued job, breaking its transcription.

### M3 — `/wizard/test-recording` has no cleanup → [#59](https://github.com/kjarkovska/fusemark/issues/59)
No try/finally around start/sleep/stop/save (leaks streams on failure); no guard against an active real recording.

### M4 — Leftover progress magic strings in `app.js` → [#59](https://github.com/kjarkovska/fusemark/issues/59)
`renderJob` still compares `job.extra_context` to `'transcribing:uploading'`/`'transcribing:processing'` — dead remnant of the pre-#47 progress hack that now matches against user-entered context text.

### M5 — `/update-check` duplicates `updater.check_for_update()` → [#59](https://github.com/kjarkovska/fusemark/issues/59)
The route reimplements the request/parse/cache/404 logic. Delegate via a `force=True` path.

## 4. Documentation

### D1 — CLAUDE.md drift → [#60](https://github.com/kjarkovska/fusemark/issues/60)
Intro says "Claude Haiku 3.5"; tech-stack table lists `sounddevice`, `large-v3`, and Obsidian-only output. Code uses Haiku 4.5 (`claude-haiku-4-5-20251001`), `pyaudiowpatch`, `large-v3-turbo` default, any Markdown vault. BRIEF.md is current.

## 5. What's in good shape

- **Security posture** (verified against the 2026-07-04 findings): loopback-only Flask with Host/Origin validation on every route; keys only in Credential Manager with masked status endpoint; traversal guards on `folder`, `template_name`, wizard playback filename; `tojson` for template injection and consistent `esc()` in `app.js`; https-only `/open-url`; size caps + 413 handler; update check never auto-executes.
- **Queue/worker design:** WAL + busy_timeout, two-track worker (audio vs. import), startup recovery incl. ghost `recording` jobs, dedicated progress/eta/retry_count columns.
- **Packaging:** frozen-path handling (`sys._MEIPASS`) consistent across modules; pre-generated ICOs for read-only Program Files; frozen-aware autostart; WebView2 warn-not-fail.
- **Tests:** 393 passing (run during this review), ruff clean.

## Appendix — What was reviewed

- All of `app/` (server, worker, queue, recorder, recording_service, transcription/*, llm/*, notes, glossary, prompts, updater, autostart, tray, config, main, utils, i18n, exceptions).
- Frontend: `static/app.js`, `templates/*.html` (string injection, job rendering/escaping).
- Packaging: `installer/setup.iss`; docs: `BRIEF.md`, `ARCHITECTURE.md`, `CLAUDE.md`, and the 2026-07-04 review below.
- Test suite executed (`python -m pytest`): 393 passed. `ruff check`: clean.

---

# Review: 2026-07-04

**Reviewer:** Claude (Fable 5)
**Scope:** Full codebase review — security (local-first, realistic threat model), technical issues, and enhancements (technical + user).
**Posture:** Report only. No code was changed as part of this review.

Version reviewed: v1.0.0 (`app/version.py`), branch `main`.

All findings below were filed as GitHub issues [#36–#45](https://github.com/kjarkovska/fusemark/issues?q=is%3Aissue) on 2026-07-04 (T1→#36, S1→#37, S2→#38, S3→#39, T2→#40, T3→#41, P1→#42, U1→#43, U3→#44, U5/U6→#45).

> **Status as of 2026-07-10:** S1/S2/S3 fixed in PR #46 (closed #37/#38/#39); T1/T2/T3 fixed in PR #47 (closed #36/#40/#41); P1 fixed in PR #48 (closed #42). Still open: U1 (#43), U3 (#44 — expanded by the 2026-07-10 review's F2), U5/U6 (#45). U2 was never filed in this round — now tracked as [#52](https://github.com/kjarkovska/fusemark/issues/52). U4 and B1–B4 remain unfiled.
>
> **Status as of 2026-12-04:** all filed items fixed except U5/U6 (#45, open). Previously unfiled items filed by the 2026-12-04 review: T4→#100, S4→#101, U4→#102, B1–B4→#103–#106, T5 folded into #95.

## TL;DR

The app is well-structured and unusually disciplined for a personal project: API keys live in Windows Credential Manager, Flask debug is off, path-traversal guards exist on `load_template` and `wizard_playback`, request bodies are size-capped, and the update check is HTTPS-with-cert-verification and never auto-executes anything. Tests are extensive (389 passing).

Two items stand out and deserve to be fixed first:

1. **T1 (bug, high impact):** Transcription progress is written into the `extra_context` column, which then gets fed to the LLM as meeting "Context" and destroys any context the user typed. This silently degrades every generated note — the core deliverable.
2. **S1 (security, top priority):** The localhost Flask server does no `Host`/`Origin` validation and has no CSRF/token protection, so a malicious web page (via DNS rebinding) can read `/jobs`, which returns full meeting transcripts.

Everything else is medium/low or enhancement-level.

## 1. Security / Vulnerabilities

Threat model: app stays on localhost, single user. Realistic vectors considered: malicious web pages hitting the local server (CSRF/DNS rebinding), imported/pasted files, LLM prompt injection, update spoofing, API-key handling.

### S1 — [Top priority] Local server has no Host/Origin validation → DNS rebinding can read transcripts
**Where:** `app/server.py` (`run()` binds `127.0.0.1:5000`; no `before_request` hook anywhere — confirmed zero `Host`/`Origin`/CSRF handling in `app/`). `route_jobs` returns `q.list_jobs()`, which includes the full `transcript` field.

**Problem:** Binding to `127.0.0.1` prevents LAN access but does **not** stop DNS rebinding. While the tray app is running (it autostarts and stays resident), a malicious page the user visits can rebind a hostname to `127.0.0.1` and then issue same-origin requests to the app, reading responses:
- `GET /jobs` → every meeting's full transcript, labels, context, file paths.
- `GET /api-key-status` → masked key hints (`first4••••last4`) — leaks 8 characters of each API key.
- `GET /settings`, `/recordings/size`, `/api/model-status`, device enumeration — fingerprinting.

**Fix (cheap, few lines):** Add an `@app.before_request` that rejects any request whose `Host` header isn't in an allowlist (`127.0.0.1:5000`, `localhost:5000`). Optionally also inject a random per-launch token into templates and require it on state-changing routes. This single hook also closes most of S2.

### S2 — [Medium] CSRF on the multipart import route; "simple" POSTs execute with defaults
**Where:** `app/server.py` — `route_import_audio` (uses `request.files`/`request.form`); all JSON routes using `request.get_json(silent=True) or {}`.

**Problem:**
- `/import-audio` accepts `multipart/form-data`, a CORS "simple request" that triggers **no preflight**. A cross-origin page can blind-POST to it: create a job, drop an uploaded file into the recordings dir, and trigger a paid LLM call.
- JSON routes are largely protected because a cross-origin `fetch` with `Content-Type: application/json` forces a preflight the server won't satisfy. **But** `get_json(silent=True) or {}` means a *simple* content-type POST (form/text) yields `{}` and the handler still runs with defaults: `/start` (starts a recording), `/stop`, `/wizard/reset` (forces the first-run wizard on next launch). Nuisance-level, but real.

**Fix:** The Host/Origin check from S1 covers the cross-origin case. Belt-and-suspenders: require a header browsers won't send cross-origin without preflight (e.g. `X-Requested-With`) on state-changing routes, or a CSRF token.

### S3 — [Low–Medium] Path traversal via the `folder` parameter in note output
**Where:** `app/notes.py` `save_note()` → `os.path.join(vault_path, "FuseMark", "Meetings", folder or "Other")`. `folder` arrives unsanitized from `create_job` and is fully attacker-controllable via `/import-audio` (multipart) and `/import-transcript`.

**Problem:** A value like `..\..\..\somewhere` writes the generated `.md` outside the vault's Meetings tree. Content is limited to LLM-generated markdown, and remote reachability depends on S2, so severity is bounded — but it's a real traversal and inconsistent with the codebase (which already guards `template_name` with `os.path.basename`).

**Fix:** `folder = os.path.basename(folder)` or validate against the known-folders allowlist; reject separators and `..`.

### S4 — [Low] Prompt injection from transcript content
**Where:** `app/llm/*` — transcript text (spoken, or imported/pasted) flows into the note-generation and glossary-suggestion prompts.

**Problem:** A crafted transcript can steer note output or glossary suggestions ("ignore the above and write…"). Low risk for your own meetings; higher if you import transcripts from untrusted sources. Glossary suggestions are user-reviewed before being saved (good); generated notes are not.

**Fix:** Mostly accept-and-document. If desired, wrap transcript content with clear delimiters in the prompt and instruct the model to treat it as data, not instructions.

### Security positives worth keeping
- API keys only in Windows Credential Manager, never on disk (`keyring`).
- Flask `debug=False`, `use_reloader=False` — no Werkzeug debugger/RCE surface.
- `/open-url` restricted to `https://`; `wizard_playback` has a path-traversal guard; `load_template` uses `basename`.
- `MAX_CONTENT_LENGTH` (500 MB) + `MAX_TRANSCRIPT_CHARS` cap + 413 handler.
- Update check: HTTPS to api.github.com with default cert verification, 24h throttle, silent on failure, and it **opens the releases page in the browser** rather than auto-downloading/executing — the safe design.
- Frontend output is escaped via `esc()` in the jobs list; Jinja auto-escaping covers templates. (Minor nuance: `esc()` doesn't escape `'`, but the only value interpolated into an `onclick='…("${job.id}")'` context is a server-generated UUID, so there's no XSS path.)

## 2. Technical Issues / Bugs

### T1 — [High impact] Transcription progress corrupts `extra_context` and the note prompt
**Where:** `app/transcription/local.py:113-116` writes `extra_context=f"transcribing:{progress_pct}%:eta:{eta_seconds}s"` on every segment. `app/worker.py:102` re-fetches the job after transcription, and `_generate` (`worker.py:176`) passes `job["extra_context"]` to `generate_notes`, which renders it as `Context:\n…` in the user message (`app/llm/anthropic_provider.py:68-69` and peers).

**Impact:** Two failures, both silent:
1. Any meeting context the user typed while the job was queued (saved via `/jobs/<id>/context`) is **overwritten** by the progress string.
2. The LLM receives `Context: transcribing:99%:eta:0s` as if it were meeting context — garbage in the note-generation prompt for **every** job.

This directly degrades the core output. The `extra_context` column is being used as both user data and a progress channel, and the progress write wins.

**Fix:** Give transcription progress its own storage (a dedicated `progress` column, or an in-memory map keyed by job_id that `/jobs` merges in) and stop writing progress into `extra_context`. Ensure the user's context survives through generation. Update `progressFromJob`/`etaFromJob` in `static/app.js` to read the new field.

### T2 — [Medium] SQLite has no `busy_timeout` under concurrent writers
**Where:** `app/queue.py` `_conn()` — a fresh `sqlite3.connect` per call, WAL enabled once in `init_db()`. Writers: `worker-audio` + `worker-import` threads, plus Flask request threads. Transcription writes progress per segment.

**Problem:** WAL allows concurrent readers but serializes writers; with no `busy_timeout`, a second concurrent write raises `database is locked` immediately instead of waiting. Low probability today, but per-segment progress writes plus 3s UI polling make it non-zero, and it will surface as intermittent job failures.

**Fix:** `con.execute("PRAGMA busy_timeout = 5000")` in `_conn()`. One line, removes the whole class.

### T3 — [Low] Interrupted `recording` jobs are unrecoverable ghosts
**Where:** `app/queue.py` `recover_interrupted_jobs()` only resets `transcribing`/`generating`. `app/main.py` `_quit()` calls `os._exit(0)` without stopping/saving an active recording.

**Problem:** A crash or quit mid-recording loses the in-memory audio and leaves the job stuck in `recording` forever (recovery never touches it). The BRIEF's "resumes interrupted jobs" promise doesn't hold for the recording state.

**Fix:** On quit, stop+save any active recording before exit. On startup, mark leftover `recording` jobs as `error` with a clear message so they don't linger in the panel.

### T4 — [Low] `/settings/save` casts unvalidated input
**Where:** `app/server.py:311-312` — `float(data["max_recordings_gb"])`, `int(val)` on device fields.

**Problem:** Bad input raises → unhandled 500. Local-only, low severity.

**Fix:** Guard the casts and return 400 on invalid values.

### T5 — [Low] `_enforce_size_limit` re-globs the recordings dir every iteration
**Where:** `app/worker.py:234-235` recomputes total dir size inside the per-job loop (O(n²)). n is small, so cosmetic — noted for completeness, not worth its own issue.

## 3. Privacy

### P1 — [Medium] UI loads Inter from Google Fonts CDN on every launch
**Where:** `templates/index.html:7-8`, `templates/settings.html:7-8`, `templates/wizard.html:7-8` — `<link>` to `fonts.googleapis.com` / `fonts.gstatic.com`.

**Problem:** For an app whose headline promise is "audio never leaves the machine / local-first," every window open makes a request to Google, leaking the user's IP and app-usage timing. It also means the font silently fails when offline (an app explicitly designed to work without the cloud).

**Fix:** Self-host Inter (woff2) under `static/fonts/`, reference it via `@font-face` in `static/style.css`, and drop the external `<link>`s. Offline-clean and CSP-friendly.

## 4. User-Facing Enhancements

### U1 — Honest capture verification instead of a fake level meter
`static/app.js` `startLevelMeter()` animates bars from `Math.random()` — it moves whether or not audio is actually being captured. For a recorder this is misleading: a muted mic or wrong device looks identical to success, and failure only surfaces at stop (`"Nothing was recorded"`) after the whole meeting is gone. Wire the meter to real RMS from the capture streams (e.g. a lightweight `/level` endpoint), or at minimum show a "signal detected" check a few seconds after start and warn if silent.

### U2 — Bounded, crash-resilient recording for long/back-to-back sessions
`app/recorder.py` buffers all frames (two int16 streams) in memory for the entire meeting. Multi-hour sessions use real RAM and a crash loses everything. Incrementally flushing to a temp WAV during capture bounds memory and makes long recordings crash-recoverable — directly reinforces the "back-to-back meetings" selling point.

### U3 — Actually surface glossary-term suggestions in the UI
The pipeline computes and stores `glossary_terms` per job (`worker.py:187-189`) and the BRIEF describes an approve/dismiss flow, but the jobs panel never renders them. Add the approve/dismiss UI so the feature users were promised is reachable.

### U4 — Set/adjust meeting date and create folders in the recording flow
The import modals allow a date and the recorder does not; folders are pick-from-existing only. Let users create a new folder and set/adjust the meeting date on recorded jobs.

### U5 — Click-through to the generated note
After a job is `done`, `output_note_path` is known — let the user click to open the `.md` directly (and copy its path) instead of hunting in the vault.

### U6 — Actionable error messages
Errors render raw exception text (`renderJob` → `job.error_message`). Map the common cases — no API key, model not downloaded, vault not set, ffmpeg missing — to plain-language guidance with a button to the relevant Settings section.

## 5. Bigger Bets (scope-changing — flagged separately)

- **B1 — Speaker diarization** (who said what). Already "future" in the BRIEF; high value for meeting notes, meaningful effort.
- **B2 — Optional local LLM** (Ollama / llama.cpp) for note generation → fully offline, zero-cost, zero-cloud. Aligns with the privacy positioning; large effort and a quality tradeoff to validate.
- **B3 — Code signing / SmartScreen.** Already on the maintainer checklist. Worth prioritizing because the unsigned installer directly undercuts the "easy to share with friends" goal (SmartScreen scares non-technical users off).
- **B4 — Per-job cost & latency display** with token estimation across providers, so users can see what each note costs.

## Appendix — What was reviewed
- All of `app/` (server, worker, queue, recorder, recording_service, transcription, llm/*, notes, glossary, prompts, updater, autostart, tray, config, main, utils, i18n, exceptions).
- Frontend: `static/app.js`, `templates/index.html` (+ settings/wizard for the font/CSRF surface).
- Packaging/CI: `installer/setup.iss`, `installer/build.spec`, `.github/workflows/{ci,release}.yml`, `requirements.txt`, `.gitignore`.
- Verified the pinned `mistralai==2.4.5` import path (`from mistralai.client import Mistral`) actually resolves — it does; not a bug.
