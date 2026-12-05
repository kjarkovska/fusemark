'use strict';

// static/app.js is a plain browser script (no module system, no bundler —
// it's served as-is by Flask). To load it under Node's test runner, this
// file stubs just enough of the DOM global for app.js's one piece of
// top-level (not-inside-a-function) DOM code — the DOMContentLoaded
// registration — to no-op instead of throwing on `document is not defined`.
//
// Scope: this suite covers app.js's pure/DOM-free logic layer only (string
// escaping, JSON parsing, formatting, the level-meter math, the glossary
// selection Set). Anything that actually touches document/fetch — renderJob,
// pollLevel, refreshJobs, the various submit* handlers — is not covered here
// and would need a real or simulated DOM (e.g. jsdom) to test meaningfully;
// deliberately not pulling in that dependency for a handful of functions.

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

global.document = {addEventListener() {}};
global.window = {
  STRINGS: {
    status_recording: 'Recording',
    status_queued: 'Queued',
    status_transcribing: 'Transcribing',
    status_generating: 'Generating',
    status_done: 'Done',
    status_error: 'Error',
  },
};

const app = require(path.join('..', '..', 'static', 'app.js'));

// ------------------------------------------------------------------
// esc()
// ------------------------------------------------------------------

test('esc escapes html-significant characters, including single quotes', () => {
  assert.equal(app.esc(`<script>&"'</script>`), '&lt;script&gt;&amp;&quot;&#39;&lt;/script&gt;');
});

test('esc coerces non-string input', () => {
  assert.equal(app.esc(42), '42');
});

// ------------------------------------------------------------------
// parseGlossaryTerms()
// ------------------------------------------------------------------

test('parseGlossaryTerms returns [] for falsy input', () => {
  assert.deepEqual(app.parseGlossaryTerms(''), []);
  assert.deepEqual(app.parseGlossaryTerms(null), []);
  assert.deepEqual(app.parseGlossaryTerms(undefined), []);
});

test('parseGlossaryTerms returns [] for invalid JSON rather than throwing', () => {
  assert.deepEqual(app.parseGlossaryTerms('not json'), []);
});

test('parseGlossaryTerms returns [] when the JSON is not an array', () => {
  assert.deepEqual(app.parseGlossaryTerms('{"a":1}'), []);
});

test('parseGlossaryTerms filters out non-object / missing-canonical entries', () => {
  const raw = JSON.stringify([
    {canonical: 'Jira', context: 'tracker'},
    'not an object',
    {no_canonical: true},
    null,
    42,
  ]);
  assert.deepEqual(app.parseGlossaryTerms(raw), [{canonical: 'Jira', context: 'tracker'}]);
});

// ------------------------------------------------------------------
// progressFromJob() / etaFromJob() / statusLabel()
// ------------------------------------------------------------------

test('progressFromJob defaults to 0 when absent', () => {
  assert.equal(app.progressFromJob({}), 0);
  assert.equal(app.progressFromJob({progress: 42}), 42);
});

test('etaFromJob formats seconds as mm:ss', () => {
  assert.equal(app.etaFromJob({eta: 125}), '02:05');
  assert.equal(app.etaFromJob({eta: 5}), '00:05');
});

test('etaFromJob returns null when eta is null or absent', () => {
  assert.equal(app.etaFromJob({}), null);
  assert.equal(app.etaFromJob({eta: null}), null);
});

test('statusLabel maps known statuses and falls back to the raw value', () => {
  assert.equal(app.statusLabel('done'), 'Done');
  assert.equal(app.statusLabel('some_unknown_status'), 'some_unknown_status');
});

// ------------------------------------------------------------------
// formatLocalDate()
// ------------------------------------------------------------------

test('formatLocalDate returns blank for falsy input', () => {
  assert.equal(app.formatLocalDate(''), '');
  assert.equal(app.formatLocalDate(null), '');
});

test('formatLocalDate formats an ISO string as "YYYY-MM-DD HH:MM"', () => {
  // Not asserting an exact clock time — that's timezone-dependent (local
  // time, by design, so the user sees their own wall clock) and would flake
  // between a dev machine and a CI runner in a different zone.
  assert.match(app.formatLocalDate('2026-01-15T09:05:00Z'), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
});

// ------------------------------------------------------------------
// stripVtt()
// ------------------------------------------------------------------

test('stripVtt drops the WEBVTT header and timestamp cue lines', () => {
  const vtt = 'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<v Speaker>Hello world</v>\n';
  assert.equal(app.stripVtt(vtt), 'Hello world');
});

test('stripVtt handles multiple cues', () => {
  const vtt = [
    'WEBVTT', '',
    '00:00:01.000 --> 00:00:02.000',
    '<v Alice>First line</v>',
    '00:00:03.000 --> 00:00:04.000',
    '<v Bob>Second line</v>',
  ].join('\n');
  assert.equal(app.stripVtt(vtt), 'First line\nSecond line');
});

// ------------------------------------------------------------------
// toggleGlossaryTerm() / glossarySelection
// ------------------------------------------------------------------

test('toggleGlossaryTerm adds/removes canonicals from the job selection Set', () => {
  app.glossarySelection['job-1'] = new Set(['Jira']);
  app.toggleGlossaryTerm('job-1', 'Kanban', true);
  assert.ok(app.glossarySelection['job-1'].has('Kanban'));
  app.toggleGlossaryTerm('job-1', 'Jira', false);
  assert.ok(!app.glossarySelection['job-1'].has('Jira'));
});

test('toggleGlossaryTerm is a no-op for a job id with no seeded selection', () => {
  delete app.glossarySelection['no-such-job'];
  assert.doesNotThrow(() => app.toggleGlossaryTerm('no-such-job', 'Whatever', true));
});

// ------------------------------------------------------------------
// levelToBarHeight()
// ------------------------------------------------------------------

test('levelToBarHeight floors silence to a visible sliver, not zero', () => {
  const {heightPx, opacity} = app.levelToBarHeight(0);
  assert.equal(heightPx, Math.round(0.06 * 16));
  assert.ok(opacity > 0);
});

test('levelToBarHeight caps at the full 16px bar height', () => {
  assert.equal(app.levelToBarHeight(1).heightPx, 16);
  assert.equal(app.levelToBarHeight(5).heightPx, 16); // over-driven input still clamps
});

// ------------------------------------------------------------------
// recordingSyncAction() — keeping the page in step with the server (#80)
// ------------------------------------------------------------------

test('recordingSyncAction enters recording UI when the server started one elsewhere', () => {
  assert.equal(app.recordingSyncAction(true, false, false), 'enter');
});

test('recordingSyncAction leaves recording UI when the server stopped elsewhere', () => {
  assert.equal(app.recordingSyncAction(false, true, false), 'leave');
});

test('recordingSyncAction does nothing when page and server agree', () => {
  assert.equal(app.recordingSyncAction(true, true, false), null);
  assert.equal(app.recordingSyncAction(false, false, false), null);
});

test('recordingSyncAction defers to an in-flight start/stop from this page', () => {
  assert.equal(app.recordingSyncAction(true, false, true), null);
  assert.equal(app.recordingSyncAction(false, true, true), null);
});

// ------------------------------------------------------------------
// errorInfo() / retryInfo() — friendly job errors (#45)
// ------------------------------------------------------------------

Object.assign(window.STRINGS, {
  err_api_key: 'Key missing.',
  err_vault_missing: 'Choose a vault.',
  err_no_speech: 'No speech.',
  err_llm_request: 'Provider refused:',
  err_llm_unavailable: 'Provider busy.',
  btn_open_settings_ai: 'Open AI settings',
  btn_open_settings_vault: 'Choose vault folder',
  msg_retrying_in: 'Retrying in {time} (attempt {n}/{max})',
  msg_retrying_now: 'Retrying shortly (attempt {n}/{max})',
});

test('errorInfo maps a known code to a friendly message, raw text as details, and a fix link', () => {
  const info = app.errorInfo({error_code: 'api_key', error_message: 'Generation failed: Invalid API key for Anthropic.'});
  assert.equal(info.message, 'Key missing.');
  assert.equal(info.details, 'Generation failed: Invalid API key for Anthropic.');
  assert.deepEqual(info.action, {label: 'Open AI settings', href: '/settings#llm'});
});

test('errorInfo points a missing vault at the data tab', () => {
  assert.equal(app.errorInfo({error_code: 'vault_missing', error_message: 'x'}).action.href, '/settings#data');
});

test('errorInfo has no fix link for causes Settings cannot fix', () => {
  assert.equal(app.errorInfo({error_code: 'no_speech', error_message: 'x'}).action, null);
});

test('errorInfo keeps the readable provider reason for a refused request', () => {
  const info = app.errorInfo({
    error_code: 'llm_request',
    error_message: 'Generation failed: Anthropic could not find the AI model — it may have been retired.',
  });
  assert.equal(info.message, 'Provider refused: Anthropic could not find the AI model — it may have been retired.');
});

test('errorInfo falls back to the raw message for jobs without a code', () => {
  const info = app.errorInfo({error_code: null, error_message: 'Old style error'});
  assert.deepEqual(info, {message: 'Old style error', details: '', action: null});
});

test('retryInfo shows the wait and attempt for a job waiting to retry', () => {
  const now = Date.parse('2026-12-05T10:00:00Z');
  const job = {status: 'queued', retry_count: 2, next_attempt_at: '2026-12-05T10:02:00+00:00'};
  assert.equal(app.retryInfo(job, now), `Retrying in 2 min (attempt 2/${app.JOB_MAX_RETRIES})`);
});

test('retryInfo says "shortly" once the retry time has passed', () => {
  const now = Date.parse('2026-12-05T10:05:00Z');
  const job = {status: 'queued', retry_count: 1, next_attempt_at: '2026-12-05T10:02:00+00:00'};
  assert.equal(app.retryInfo(job, now), `Retrying shortly (attempt 1/${app.JOB_MAX_RETRIES})`);
});

test('retryInfo is empty for fresh queued jobs and for other statuses', () => {
  assert.equal(app.retryInfo({status: 'queued', retry_count: 0}), '');
  assert.equal(app.retryInfo({status: 'done', retry_count: 3}), '');
});

test('formatWait rounds to seconds under a minute and minutes above', () => {
  assert.equal(app.formatWait(45.4), '45 s');
  assert.equal(app.formatWait(0.2), '1 s');
  assert.equal(app.formatWait(119), '2 min');
});

// ------------------------------------------------------------------
// Collapsible cards + audio question (#45 follow-up)
// ------------------------------------------------------------------

Object.assign(window.STRINGS, {hint_terms: 'glossary: {n}', hint_audio: 'recording'});

test('done cards start collapsed, error cards expanded, active cards always expanded', () => {
  assert.equal(app.isJobExpanded({id: 'a', status: 'done'}), false);
  assert.equal(app.isJobExpanded({id: 'b', status: 'error'}), true);
  assert.equal(app.isJobExpanded({id: 'c', status: 'transcribing'}), true);
  assert.equal(app.isJobExpanded({id: 'd', status: 'queued'}), true);
});

test('the audio question needs a recording that is still on disk', () => {
  const done = {status: 'done', keep_audio: null};
  assert.equal(app.needsAudioDecision({...done, has_audio: true}), true);
  assert.equal(app.needsAudioDecision({...done, has_audio: false}), false);   // imported transcript / auto-deleted
  assert.equal(app.needsAudioDecision({...done, has_audio: true, keep_audio: 1}), false);
  assert.equal(app.needsAudioDecision({status: 'error', keep_audio: null, has_audio: true}), false);
});

test('collapsedHint lists what a collapsed card is waiting for', () => {
  const terms = JSON.stringify([{canonical: 'Jira'}, {canonical: 'SAP'}]);
  assert.equal(app.collapsedHint({status: 'done', glossary_terms: terms, keep_audio: null, has_audio: true}),
               'glossary: 2 · recording');
  assert.equal(app.collapsedHint({status: 'done', glossary_terms: null, keep_audio: 1, has_audio: true}), '');
});

// ------------------------------------------------------------------
// Remove-from-queue popup (#45)
// ------------------------------------------------------------------

test('removableFiles offers only files that still exist', () => {
  assert.deepEqual(
    app.removableFiles({output_note_path: 'n.md', note_exists: true,
                        transcript_path: 't.md', transcript_exists: false, has_audio: true}),
    {note: true, transcript: false, audio: true});
  assert.deepEqual(app.removableFiles({output_note_path: null, transcript_path: null, has_audio: false}),
                   {note: false, transcript: false, audio: false});
});

test('formatBytes shows MB, or GB from 1 GB up', () => {
  assert.equal(app.formatBytes(12 * 1024 ** 2), '12 MB');
  assert.equal(app.formatBytes(100), '1 MB');
  assert.equal(app.formatBytes(1.5 * 1024 ** 3), '1.5 GB');
});

// ------------------------------------------------------------------
// Transcript-only mode (#82)
// ------------------------------------------------------------------

Object.assign(window.STRINGS, {
  outcome_note: 'Note',
  outcome_transcript: 'Transcript',
  plan_then_notes: 'then notes',
  plan_transcript_only: 'transcript only',
});

test('wantsNotes is false only for an explicit 0', () => {
  assert.equal(app.wantsNotes({generate_notes: 0}), false);
  assert.equal(app.wantsNotes({generate_notes: 1}), true);
  assert.equal(app.wantsNotes({}), true);
});

test('outcomeLabel reflects what a finished job produced', () => {
  assert.equal(app.outcomeLabel({status: 'done', output_note_path: 'n.md', transcript_path: 't.md'}), 'Note');
  assert.equal(app.outcomeLabel({status: 'done', transcript_path: 't.md'}), 'Transcript');
  assert.equal(app.outcomeLabel({status: 'done'}), 'Done');
});

test('planLabel shows only for unfinished jobs', () => {
  assert.equal(app.planLabel({status: 'queued', generate_notes: 0}), 'transcript only');
  assert.equal(app.planLabel({status: 'transcribing', generate_notes: 1}), 'then notes');
  assert.equal(app.planLabel({status: 'done', generate_notes: 0}), '');
  assert.equal(app.planLabel({status: 'error', generate_notes: 1}), '');
});

test('canGenerateNotes only for a done job with a transcript and no note', () => {
  assert.equal(app.canGenerateNotes({status: 'done', transcript_path: 't.md'}), true);
  assert.equal(app.canGenerateNotes({status: 'done', transcript_path: 't.md', output_note_path: 'n.md'}), false);
  assert.equal(app.canGenerateNotes({status: 'done'}), false);
  assert.equal(app.canGenerateNotes({status: 'error', transcript_path: 't.md'}), false);
});
