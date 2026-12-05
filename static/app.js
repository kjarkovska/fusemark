// app.js — FuseMark frontend logic

let recording = false;
let timerInterval = null;
let timerSeconds = 0;
let jobsPollInterval = null;
let levelMeterInterval = null;
let levelHistory = [];
const METER_BARS = 14;

// jobId -> Set<canonical> of currently-checked glossary suggestions. Lives
// outside the DOM because refreshJobs() rebuilds #jobs-list from scratch
// every 3s, which would otherwise wipe out checkbox state on every poll.
let glossarySelection = {};
// Finished cards the user expanded/collapsed, by job id → bool. Survives the
// 3 s re-render so a card doesn't snap shut while in use; resets on reload.
let jobExpanded = {};
let lastJobs = [];

// ------------------------------------------------------------------
// Recording
// ------------------------------------------------------------------

async function toggleRecording() {
  if (recording) {
    await stopRecording();
  } else {
    await startRecording();
  }
}

// True while this page's own /start or /stop request is in flight, so
// syncRecordingState() doesn't fight the click handler over the UI.
let recordingRequestPending = false;

async function startRecording() {
  const label = document.getElementById('label')?.value || '';
  const folder = document.getElementById('folder')?.value || 'Other';
  const template = document.getElementById('template')?.value || '';
  const notesBox = document.getElementById('generate-notes');
  const meetingLanguage = document.getElementById('meeting-language')?.value;

  recordingRequestPending = true;
  try {
    const res = await fetch('/start', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({label, folder, template,
                            ...(notesBox ? {generate_notes: notesBox.checked} : {}),
                            ...(meetingLanguage ? {meeting_language: meetingLanguage} : {})}),
    });

    if (!res.ok) {
      const err = await res.json();
      alert(window.STRINGS.msg_error_prefix + (err.error || res.status));
      return;
    }

    enterRecordingUI(0);
  } finally {
    recordingRequestPending = false;
  }
}

async function stopRecording() {
  const scratch = document.getElementById('scratch')?.value || '';

  // Update UI immediately — ffmpeg encoding on the server can take several seconds
  recordingRequestPending = true;
  recording = false;
  stopTimer();
  stopLevelMeter();
  setRecorderUI('stopping');
  if (document.getElementById('scratch')) {
    document.getElementById('scratch').value = '';
  }

  try {
    const res = await fetch('/stop', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({scratch_notes: scratch}),
    });

    setRecorderUI(false);

    if (!res.ok) {
      const err = await res.json();
      alert(window.STRINGS.msg_error_prefix + (err.error || res.status));
      return;
    }

    refreshJobs();
  } finally {
    recordingRequestPending = false;
  }
}

function enterRecordingUI(elapsedSeconds) {
  recording = true;
  setRecorderUI(true);
  startTimer(elapsedSeconds);
  startLevelMeter();
}

function leaveRecordingUI() {
  recording = false;
  stopTimer();
  stopLevelMeter();
  setRecorderUI(false);
}

// Pure so it's directly testable: what the page should do, given the
// server's recording state and its own. A request from this page that is
// still in flight always wins — its own handler will update the UI.
function recordingSyncAction(serverRecording, uiRecording, requestPending) {
  if (requestPending) return null;
  if (serverRecording && !uiRecording) return 'enter';
  if (!serverRecording && uiRecording) return 'leave';
  return null;
}

// A recording can also be started or stopped from the tray while this page
// is open (or hidden in the tray) — keep the page in step with the server
// instead of only checking once on load (#80).
async function syncRecordingState() {
  if (!document.getElementById('rec-btn')) return;
  let status;
  try {
    status = await fetch('/status').then(r => r.json());
  } catch (_) {
    return;
  }
  const action = recordingSyncAction(status.recording, recording, recordingRequestPending);
  if (action === 'enter') {
    enterRecordingUI(status.elapsed_seconds || 0);
  } else if (action === 'leave') {
    leaveRecordingUI();
    refreshJobs();
  }
}

function setRecorderUI(state) {
  const btn = document.getElementById('rec-btn');
  const panel = document.getElementById('recorder');
  if (!btn) return;
  if (state === true) {
    btn.textContent = window.STRINGS.btn_stop_recording;
    btn.className = 'btn-stop';
    btn.disabled = false;
    panel?.classList.add('is-recording');
  } else if (state === 'stopping') {
    btn.textContent = window.STRINGS.btn_saving;
    btn.className = 'btn-stop';
    btn.disabled = true;
    panel?.classList.remove('is-recording');
  } else {
    btn.textContent = window.STRINGS.btn_start_recording;
    btn.className = 'btn-start';
    btn.disabled = false;
    panel?.classList.remove('is-recording');
  }
}

// ------------------------------------------------------------------
// Level meter
// ------------------------------------------------------------------

function startLevelMeter() {
  const meter = document.getElementById('level-meter');
  if (!meter) return;
  meter.innerHTML = Array(METER_BARS).fill(null)
    .map(() => '<span class="level-bar"></span>').join('');
  levelHistory = Array(METER_BARS).fill(0);
  clearInterval(levelMeterInterval);  // never run two pollers at once
  pollLevel();
  levelMeterInterval = setInterval(pollLevel, 250);
}

// Pure so it's directly testable (see tests/js/app.test.js) — maps a 0-1 RMS
// reading to a bar height/opacity, floored so silence still shows a sliver
// rather than disappearing, capped at the 16px bar height.
function levelToBarHeight(level) {
  const l = Math.max(0.06, Math.min(1, level * 6));
  return {heightPx: Math.round(l * 16), opacity: 0.6 + l * 0.4};
}

async function pollLevel() {
  const meter = document.getElementById('level-meter');
  if (!meter) return;
  try {
    const d = await fetch('/level').then(r => r.json());
    // One scalar per poll, scrolled through a fixed-length history — turns
    // real (mono) signal strength into the same left-to-right bar look the
    // old fake meter had.
    levelHistory.push(Math.max(d.system, d.mic));
    levelHistory.shift();

    meter.querySelectorAll('.level-bar').forEach((bar, i) => {
      const {heightPx, opacity} = levelToBarHeight(levelHistory[i]);
      bar.style.height = `${heightPx}px`;
      bar.style.opacity = String(opacity);
    });

    const warning = document.getElementById('level-warning');
    if (warning) warning.style.display = d.mic_silent ? '' : 'none';
  } catch (_) {}
}

function stopLevelMeter() {
  clearInterval(levelMeterInterval);
  levelMeterInterval = null;
  levelHistory = [];
  const meter = document.getElementById('level-meter');
  if (meter) {
    meter.querySelectorAll('.level-bar').forEach(bar => {
      bar.style.height = '3px';
      bar.style.opacity = '0.15';
    });
  }
  const warning = document.getElementById('level-warning');
  if (warning) warning.style.display = 'none';
}

// ------------------------------------------------------------------
// Timer
// ------------------------------------------------------------------

function startTimer(initialSeconds = 0) {
  clearInterval(timerInterval);  // never run two timers at once
  timerSeconds = initialSeconds;
  updateTimerDisplay();
  timerInterval = setInterval(() => {
    timerSeconds++;
    updateTimerDisplay();
  }, 1000);
}

function stopTimer() {
  clearInterval(timerInterval);
  timerSeconds = 0;
  updateTimerDisplay();
}

function updateTimerDisplay() {
  const el = document.getElementById('timer');
  if (!el) return;
  const m = String(Math.floor(timerSeconds / 60)).padStart(2, '0');
  const s = String(timerSeconds % 60).padStart(2, '0');
  el.textContent = `${m}:${s}`;
}

// ------------------------------------------------------------------
// Jobs panel
// ------------------------------------------------------------------

async function refreshJobs() {
  const el = document.getElementById('jobs-list');
  if (!el) return;

  const res = await fetch('/jobs');
  const jobs = await res.json();

  if (!jobs.length) {
    el.innerHTML = `
      <div class="jobs-empty-state">
        <img src="/static/img/logo-mark.svg" class="jobs-empty-logo" alt="">
        <div class="jobs-empty-title">${window.STRINGS.jobs_empty_title}</div>
        <div class="jobs-empty-hint">${window.STRINGS.jobs_empty_hint}</div>
      </div>`;
    return;
  }

  lastJobs = jobs;
  el.innerHTML = jobs.map(renderJob).join('');
  updateRecordingsSize();
}

// Keep in sync with app/worker.py MAX_RETRIES (checked by tests/test_worker.py).
const JOB_MAX_RETRIES = 5;

// error_code → [string key, settings tab to fix it] (#45)
const ERROR_INFO = {
  api_key:              ['err_api_key', 'llm', 'btn_open_settings_ai'],
  model_missing:        ['err_model_missing', 'llm', 'btn_open_settings_ai'],
  vault_missing:        ['err_vault_missing', 'data', 'btn_open_settings_vault'],
  audio_convert:        ['err_audio_convert'],
  recording_failed:     ['err_recording_failed'],
  no_speech:            ['err_no_speech'],
  transcription_failed: ['err_transcription_failed'],
  llm_request:          ['err_llm_request'],
  llm_truncated:        ['err_llm_truncated'],
  llm_unavailable:      ['err_llm_unavailable'],
  unknown:              ['err_unknown'],
};

// Plain-language explanation of a job's failure: {message, details, action}.
// details is the raw error text (shown under "Details"); action is
// {label, href} pointing at the Settings tab that fixes the cause, or null.
// Jobs from before error codes existed fall back to the raw text.
function errorInfo(job) {
  const S = window.STRINGS;
  const raw = job.error_message || '';
  const entry = ERROR_INFO[job.error_code];
  if (!entry) return {message: raw, details: '', action: null};
  const [key, tab, actionKey] = entry;
  let message = S[key] || raw;
  if (job.error_code === 'llm_request') {
    // The provider's reason is already readable (#91) — show it, not a generic line.
    message = `${message} ${raw.replace(/^Generation failed(?: after \d+ retries)?: /, '')}`;
  }
  return {
    message,
    details: raw && raw !== message ? raw : '',
    action: tab ? {label: S[actionKey], href: `/settings#${tab}`} : null,
  };
}

function formatWait(seconds) {
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  return `${Math.round(seconds / 60)} min`;
}

// "Retrying in 2 min (attempt 2/5)" for a queued job waiting out an
// automatic retry delay; '' for any other job.
function retryInfo(job, nowMs = Date.now()) {
  if (job.status !== 'queued' || !job.retry_count) return '';
  const S = window.STRINGS;
  const fill = (tpl, time) => tpl
    .replace('{time}', time).replace('{n}', job.retry_count).replace('{max}', JOB_MAX_RETRIES);
  const due = job.next_attempt_at ? Date.parse(job.next_attempt_at) : NaN;
  const wait = (due - nowMs) / 1000;
  return Number.isFinite(wait) && wait >= 1
    ? fill(S.msg_retrying_in, formatWait(wait))
    : fill(S.msg_retrying_now, '');
}

// Finished cards collapse to name + date + status. Error cards start
// expanded (the fix button must not be missed); done cards start collapsed.
function isJobExpanded(job) {
  if (job.status !== 'done' && job.status !== 'error') return true;
  return job.id in jobExpanded ? jobExpanded[job.id] : job.status === 'error';
}

function toggleJob(jobId, currentlyExpanded) {
  jobExpanded[jobId] = !currentlyExpanded;
  // Re-render from the last poll so the toggle is instant.
  const el = document.getElementById('jobs-list');
  if (el && lastJobs.length) el.innerHTML = lastJobs.map(renderJob).join('');
}

// Whether the "keep / delete recording" question applies: only a finished
// job whose recording is still on disk and that nobody has decided about.
function needsAudioDecision(job) {
  return job.status === 'done' && job.keep_audio === null && !!job.has_audio;
}

// What a collapsed card is hiding that needs the user: "glossary: 3 · recording".
function collapsedHint(job) {
  const S = window.STRINGS;
  const parts = [];
  const terms = job.status === 'done' ? parseGlossaryTerms(job.glossary_terms).length : 0;
  if (terms) parts.push(S.hint_terms.replace('{n}', terms));
  if (needsAudioDecision(job)) parts.push(S.hint_audio);
  return parts.join(' · ');
}

// --- Transcript-only mode (#82) ----------------------------------------

// generate_notes is NULL only on rows from before the column existed.
function wantsNotes(job) {
  return job.generate_notes !== 0;
}

// A finished job's outcome, derived from what it produced — not a status.
function outcomeLabel(job) {
  if (job.output_note_path) return window.STRINGS.outcome_note;
  if (job.transcript_path) return window.STRINGS.outcome_transcript;
  return statusLabel(job.status);
}

// What an unfinished job will end with: "→ transcript only" / "→ then notes".
function planLabel(job) {
  if (!['queued', 'transcribing', 'generating', 'recording'].includes(job.status)) return '';
  return wantsNotes(job) ? window.STRINGS.plan_then_notes : window.STRINGS.plan_transcript_only;
}

// A finished transcript-only job can be turned into a note later.
function canGenerateNotes(job) {
  return job.status === 'done' && !job.output_note_path && !!job.transcript_path;
}

function updateNotesFields(prefix) {
  const box = document.getElementById(`${prefix}generate-notes`);
  if (!box) return;
  const fields = document.getElementById(prefix ? 'audio-notes-fields' : 'notes-fields');
  if (fields) fields.classList.toggle('notes-fields-off', !box.checked);
  const hint = document.getElementById(`${prefix}stays-local`);
  // Hide the hint's whole row so a ticked box leaves no gap (#116 layout).
  const hintRow = hint && (hint.closest('.stays-local-row') || hint);
  if (hintRow) hintRow.style.display = box.checked ? 'none' : '';
}

async function generateNotes(jobId) {
  const res = await fetch(`/jobs/${jobId}/generate-notes`, {method: 'POST'});
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (err.error === 'no_api_key') {
      if (confirm(window.STRINGS.msg_generate_needs_key)) window.location.href = '/settings#llm';
    } else {
      alert(window.STRINGS.msg_error_prefix + (err.error || res.status));
    }
    return;
  }
  refreshJobs();
}

function renderJob(job) {
  const date = formatLocalDate(job.created_at);
  const progress = progressFromJob(job);
  const isActive = job.status === 'transcribing' || job.status === 'generating';
  const isDeletable = job.status === 'done' || job.status === 'error';
  const isError = job.status === 'error';

  const pill = `<span class="job-status status-${job.status}">${
    job.status === 'done' ? outcomeLabel(job) : statusLabel(job.status)}</span>`;
  const plan = planLabel(job);
  const planHint = plan ? ` <span class="job-plan">${esc(plan)}</span>` : '';

  const expanded = isJobExpanded(job);
  const hint = isDeletable && !expanded ? collapsedHint(job) : '';
  const toggle = isDeletable
    ? `<button class="btn-expand" onclick="event.stopPropagation(); toggleJob('${job.id}', ${expanded})" aria-expanded="${expanded}" title="${window.STRINGS.btn_expand_job}">${expanded ? '&#9662;' : '&#9656;'}</button>`
    : '';

  const retryDisabled = isError && !job.audio_exists ? ' disabled title="Recording deleted"' : '';
  const retryBtn = isError
    ? `<button class="btn-secondary btn-retry" onclick="retryJob('${job.id}')"${retryDisabled}>${window.STRINGS.btn_retry}</button>`
    : '';

  // done/error: clickable header-row with pill + expand toggle; active: header-row pill only; queued: stacked
  const header = (isActive)
    ? `<div class="job-header-row">
         <div>
           <div class="job-label">${esc(job.label || window.STRINGS.job_default_label)}</div>
           <div class="job-date">${date}${planHint}</div>
         </div>
         ${pill}
       </div>`
    : isDeletable
    ? `<div class="job-header-row job-header-toggle${expanded ? '' : ' job-header-collapsed'}" onclick="toggleJob('${job.id}', ${expanded})">
         <div>
           <div class="job-label">${esc(job.label || window.STRINGS.job_default_label)}</div>
           <div class="job-date">${date}${hint ? ` <span class="job-hint">· ${esc(hint)}</span>` : ''}</div>
         </div>
         <div style="display:flex;align-items:center;gap:6px">${pill}${toggle}</div>
       </div>`
    : `<div class="job-label">${esc(job.label || window.STRINGS.job_default_label)}</div>
       <div class="job-date">${date}${planHint}</div>
       <div class="job-pill-bottom">${pill}</div>`;

  let progressLabel = '';
  if (job.status === 'transcribing') {
    const eta = etaFromJob(job);
    progressLabel = eta ? `${progress}%, ${eta}` : `${progress}%`;
  }

  const progressBar = isActive
    ? `<div class="job-progress-row">
         <div class="progress-bar"><div class="progress-fill" style="width:${progress}%"></div></div>
       </div>
       ${progressLabel ? `<div class="job-eta">${progressLabel}</div>` : ''}`
    : '';

  const info = (isError || job.retry_count) ? errorInfo(job) : null;
  const errorCallout = isError && (info.message || info.details)
    ? `<div class="job-error">${esc(info.message)}${info.details
        ? `<details class="job-error-details"><summary>${window.STRINGS.btn_error_details}</summary><div>${esc(info.details)}</div></details>`
        : ''}</div>`
    : '';

  const fixBtn = isError && info.action
    ? `<a class="btn-secondary" href="${info.action.href}">${esc(info.action.label)}</a>`
    : '';
  // Remove from the list (not from the vault) — only inside an expanded card,
  // right-aligned in the card's last action row.
  const removeBtn = isDeletable
    ? `<button class="btn-remove" onclick="deleteJob('${job.id}')" title="${esc(window.STRINGS.title_remove_job)}">${window.STRINGS.btn_remove_job}</button>`
    : '';
  const errorActions = isError
    ? `<div class="job-error-actions">${fixBtn}${retryBtn}${removeBtn}</div>`
    : '';

  const retryText = retryInfo(job);
  const retryLine = retryText
    ? `<div class="job-retry">${esc(retryText)}${info && info.message ? ` — ${esc(info.message)}` : ''}</div>`
    : '';

  const openBtn = (what, path, exists, label) => path
    ? `<button class="btn-secondary" onclick="openJobFile('${job.id}', '${what}')"${exists ? '' : ` disabled title="${esc(window.STRINGS.msg_file_missing)}"`}>${label}</button>`
    : '';
  const resultActions = (job.status === 'done') || (isError && (job.output_note_path || job.transcript_path))
    ? `<div class="job-result-actions">${
        openBtn('note', job.output_note_path, job.note_exists, window.STRINGS.btn_open_note)}${
        openBtn('transcript', job.transcript_path, job.transcript_exists, window.STRINGS.btn_open_transcript)}${
        canGenerateNotes(job) ? `<button class="btn-secondary" onclick="generateNotes('${job.id}')">${window.STRINGS.btn_generate_notes}</button>` : ''}${
        isError ? '' : removeBtn}</div>`
    : '';

  const contextField = (!isDeletable && !isActive)
    ? `<div class="job-context">
         <input type="text" id="ctx-${job.id}" value="${esc(job.extra_context || '')}" placeholder="${window.STRINGS.placeholder_context}">
         <button class="btn-secondary" onclick="saveContext('${job.id}')">${window.STRINGS.btn_save_context}</button>
       </div>`
    : '';

  const audioDecision = needsAudioDecision(job)
    ? `<div class="job-audio">
         <button class="btn-secondary" onclick="audioDecision('${job.id}', true)" title="${esc(window.STRINGS.title_keep_audio)}">${window.STRINGS.btn_archive_audio}</button>
         <button class="btn-secondary" onclick="audioDecision('${job.id}', false)" title="${esc(window.STRINGS.title_delete_audio)}">${window.STRINGS.btn_delete_audio}</button>
       </div>`
    : '';

  const glossarySuggestions = renderGlossarySuggestions(job);

  if (!expanded) {
    return `
    <div class="job job-collapsed">
      ${header}
    </div>`;
  }

  return `
    <div class="job">
      ${header}
      ${progressBar}
      ${retryLine}
      ${resultActions}
      ${errorCallout}
      ${errorActions}
      ${contextField}
      ${audioDecision}
      ${glossarySuggestions}
    </div>`;
}

function parseGlossaryTerms(raw) {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter(t => t && typeof t === 'object' && t.canonical) : [];
  } catch (_) {
    return [];
  }
}

function renderGlossarySuggestions(job) {
  const suggested = parseGlossaryTerms(job.glossary_terms);
  if (job.status !== 'done' || !suggested.length) return '';

  // Default to all-checked the first time this job's suggestions are seen;
  // subsequent renders (every 3s poll) read back whatever the user toggled.
  if (!glossarySelection[job.id]) {
    glossarySelection[job.id] = new Set(suggested.map(t => t.canonical));
  }
  const selected = glossarySelection[job.id];

  const rows = suggested.map(t => `
    <label class="glossary-term">
      <input type="checkbox" value="${esc(t.canonical)}" ${selected.has(t.canonical) ? 'checked' : ''}
             onchange="toggleGlossaryTerm('${job.id}', this.value, this.checked)">
      <span class="glossary-term-name">${esc(t.canonical)}</span>
      ${t.context ? `<span class="glossary-context">${esc(t.context)}</span>` : ''}
    </label>`).join('');

  return `
    <div class="job-glossary">
      <div class="job-glossary-label">${window.STRINGS.label_glossary_suggestions}</div>
      ${rows}
      <div class="job-glossary-actions">
        <button class="btn-secondary" onclick="applyGlossary('${job.id}', true)">${window.STRINGS.btn_glossary_add}</button>
        <button class="btn-secondary" onclick="applyGlossary('${job.id}', false)">${window.STRINGS.btn_glossary_dismiss}</button>
      </div>
    </div>`;
}

function toggleGlossaryTerm(jobId, canonical, checked) {
  const set = glossarySelection[jobId];
  if (!set) return;
  if (checked) set.add(canonical); else set.delete(canonical);
}

async function applyGlossary(jobId, approve) {
  const selected = glossarySelection[jobId] ? Array.from(glossarySelection[jobId]) : [];
  const res = await fetch(`/jobs/${jobId}/glossary`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({approve: approve ? selected : []}),
  });
  if (!res.ok) {
    // The server kept the suggestions — leave the card and selection as is.
    const err = await res.json().catch(() => ({}));
    alert(window.STRINGS.msg_error_prefix + (err.error || res.status));
    return;
  }
  delete glossarySelection[jobId];
  refreshJobs();
}

function progressFromJob(job) {
  return job.progress || 0;
}

function etaFromJob(job) {
  if (job.eta === null || job.eta === undefined) return null;
  const secs = job.eta;
  const mm = String(Math.floor(secs / 60)).padStart(2, '0');
  const ss = String(secs % 60).padStart(2, '0');
  return `${mm}:${ss}`;
}

function statusLabel(status) {
  const labels = {
    recording: window.STRINGS.status_recording,
    queued: window.STRINGS.status_queued,
    transcribing: window.STRINGS.status_transcribing,
    generating: window.STRINGS.status_generating,
    done: window.STRINGS.status_done,
    error: window.STRINGS.status_error,
  };
  return labels[status] || status;
}

async function saveContext(jobId) {
  const val = document.getElementById(`ctx-${jobId}`)?.value || '';
  await fetch(`/jobs/${jobId}/context`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({context: val}),
  });
}

async function audioDecision(jobId, keep) {
  await fetch(`/jobs/${jobId}/audio`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({keep}),
  });
  refreshJobs();
}

async function clearCompleted() {
  await fetch('/jobs', {method: 'DELETE'});
  refreshJobs();
}

function formatBytes(n) {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
  return `${Math.max(1, Math.round(n / 1024 ** 2))} MB`;
}

// Which files the remove popup may offer to recycle: only ones that exist.
function removableFiles(job) {
  return {
    note: !!(job.output_note_path && job.note_exists),
    transcript: !!(job.transcript_path && job.transcript_exists),
    audio: !!job.has_audio,
  };
}

let removeJobId = null;

// "Remove from queue" asks first, with unticked boxes to also recycle the
// job's note / transcript / recording (#45).
function deleteJob(jobId) {
  const job = lastJobs.find(j => j.id === jobId);
  if (!job) return;
  const S = window.STRINGS;
  const files = removableFiles(job);
  removeJobId = jobId;
  document.getElementById('remove-title').textContent =
    S.title_remove_modal.replace('{label}', job.label || S.job_default_label);
  document.getElementById('remove-audio-label').textContent =
    S.label_remove_audio.replace('{size}', formatBytes(job.audio_bytes || 0));
  for (const what of ['note', 'transcript', 'audio']) {
    document.getElementById(`remove-opt-${what}`).style.display = files[what] ? '' : 'none';
    document.getElementById(`remove-${what}`).checked = false;
  }
  document.getElementById('remove-hint').style.display =
    (files.note || files.transcript || files.audio) ? '' : 'none';
  document.getElementById('remove-msg').textContent = '';
  document.getElementById('remove-modal').style.display = 'flex';
}

function closeRemoveModal() {
  document.getElementById('remove-modal').style.display = 'none';
  removeJobId = null;
}

async function confirmRemoveJob() {
  if (!removeJobId) return;
  const body = {};
  for (const what of ['note', 'transcript', 'audio']) {
    body[what] = document.getElementById(`remove-${what}`).checked;
  }
  const res = await fetch(`/jobs/${removeJobId}`, {
    method: 'DELETE',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    document.getElementById('remove-msg').textContent =
      `${window.STRINGS.msg_remove_failed} ${(err.failed || []).join(', ') || err.error || res.status}`;
    refreshJobs();
    return;
  }
  delete jobExpanded[removeJobId];
  closeRemoveModal();
  refreshJobs();
}

async function openJobFile(jobId, what) {
  const res = await fetch(`/jobs/${jobId}/open`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({what}),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    alert(err.error === 'file_missing' ? window.STRINGS.msg_file_missing : window.STRINGS.msg_open_failed);
    refreshJobs();
  }
}

async function retryJob(jobId) {
  const res = await fetch(`/jobs/${jobId}/retry`, {method: 'POST'});
  if (!res.ok) {
    const err = await res.json();
    alert(err.error || window.STRINGS.msg_retry_failed);
    return;
  }
  refreshJobs();
}

async function updateRecordingsSize() {
  const footer = document.getElementById('recordings-size-footer');
  const val = document.getElementById('recordings-size-value');
  if (!footer || !val) return;
  try {
    const data = await fetch('/recordings/size').then(r => r.json());
    val.textContent = data.size_gb >= 1
      ? data.size_gb.toFixed(2) + ' GB'
      : data.size_mb.toFixed(1) + ' MB';
    footer.style.display = '';
  } catch (_) {}
}

function formatLocalDate(isoStr) {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function esc(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// ------------------------------------------------------------------
// Init
// ------------------------------------------------------------------

document.addEventListener('DOMContentLoaded', async () => {
  updateNotesFields('');
  updateNotesFields('audio-');
  // Restore recording state after page reload, then keep it in sync with
  // recordings started/stopped from the tray (#80).
  await syncRecordingState();

  if (document.getElementById('jobs-list')) {
    refreshJobs();
    jobsPollInterval = setInterval(() => {
      refreshJobs();
      syncRecordingState();
    }, 3000);
  }

  // Re-sync immediately when the window is shown again from the tray,
  // rather than waiting for the next poll.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') syncRecordingState();
  });
  window.addEventListener('focus', syncRecordingState);
});

// ------------------------------------------------------------------
// Import Transcript Modal
// ------------------------------------------------------------------

function openImportModal() {
  const today = new Date().toISOString().slice(0, 10);
  document.getElementById('import-date').value = today;
  document.getElementById('import-modal').style.display = 'flex';
  document.getElementById('import-label').focus();
}

// The import modals close only via their X / Cancel buttons — not on an
// outside click or Escape, which silently threw away a pasted transcript or
// typed notes (#85).
function closeImportModal() {
  document.getElementById('import-modal').style.display = 'none';
  document.getElementById('import-transcript').value = '';
  document.getElementById('import-label').value = '';
  document.getElementById('import-msg').textContent = '';
}

let _audioFile = null;

function openAudioModal() {
  const today = new Date().toISOString().slice(0, 10);
  document.getElementById('audio-date').value = today;
  document.getElementById('audio-modal').style.display = 'flex';
  document.getElementById('audio-label').focus();
}

function closeAudioModal() {
  document.getElementById('audio-modal').style.display = 'none';
  _audioFile = null;
  document.getElementById('audio-file-hint').textContent = window.STRINGS.hint_audio_formats;
  document.getElementById('audio-label').value = '';
  document.getElementById('audio-scratch').value = '';
  document.getElementById('audio-msg').textContent = '';
}

function handleAudioFile(event) {
  const file = event.target.files[0];
  if (!file) return;
  _audioFile = file;
  document.getElementById('audio-file-hint').textContent = file.name;
  event.target.value = '';
}

async function submitAudioImport() {
  const msgEl = document.getElementById('audio-msg');
  if (!_audioFile) { msgEl.textContent = window.STRINGS.err_audio_required; return; }
  const fd = new FormData();
  fd.append('audio', _audioFile);
  fd.append('label', document.getElementById('audio-label').value || '');
  fd.append('folder', document.getElementById('audio-folder').value || 'Other');
  fd.append('template', document.getElementById('audio-template').value || '');
  fd.append('meeting_date', document.getElementById('audio-date').value || '');
  fd.append('scratch_notes', document.getElementById('audio-scratch').value.trim());
  const audioNotes = document.getElementById('audio-generate-notes');
  if (audioNotes) fd.append('generate_notes', audioNotes.checked ? '1' : '0');
  const audioLang = document.getElementById('audio-meeting-language');
  if (audioLang) fd.append('meeting_language', audioLang.value);
  const res = await fetch('/import-audio', {method: 'POST', body: fd});
  if (!res.ok) {
    const err = await res.json();
    msgEl.textContent = window.STRINGS.msg_error_prefix + (err.error || res.status);
    return;
  }
  closeAudioModal();
}

function stripVtt(text) {
  return text
    .split('\n')
    .filter(l => !/^WEBVTT/.test(l) && !/^\d{2}:\d{2}/.test(l))
    .map(l => l.replace(/<v [^>]+>/g, '').replace(/<\/v>/g, '').trim())
    .filter((l, i, arr) => l || (arr[i - 1] && arr[i - 1] !== ''))
    .join('\n')
    .trim();
}

function handleImportFile(event) {
  const file = event.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = e => {
    let text = e.target.result;
    if (file.name.endsWith('.vtt')) text = stripVtt(text);
    document.getElementById('import-transcript').value = text;
  };
  reader.readAsText(file, 'utf-8');
  event.target.value = '';
}

async function submitImport() {
  const transcript = document.getElementById('import-transcript').value.trim();
  if (!transcript) {
    document.getElementById('import-msg').textContent = window.STRINGS.err_transcript_empty;
    return;
  }
  const label = document.getElementById('import-label')?.value || '';
  const folder = document.getElementById('import-folder')?.value || 'Other';
  const template = document.getElementById('import-template')?.value || '';
  const meeting_date = document.getElementById('import-date')?.value || '';
  const res = await fetch('/import-transcript', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({transcript, label, folder, template, meeting_date}),
  });
  if (!res.ok) {
    const err = await res.json();
    document.getElementById('import-msg').textContent = window.STRINGS.msg_error_prefix + (err.error || res.status);
    return;
  }
  document.getElementById('import-modal').style.display = 'none';
  document.getElementById('import-transcript').value = '';
  document.getElementById('import-label').value = '';
  document.getElementById('import-msg').textContent = '';
}

// ------------------------------------------------------------------
// Test harness support — no-op in the browser (module is undefined there).
// Exposes the pure/DOM-free functions for tests/js/app.test.js; anything
// that touches document/fetch directly (renderJob, pollLevel, the various
// submit* handlers) is intentionally left out — see that file's header
// comment for why.
// ------------------------------------------------------------------

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    esc,
    errorInfo,
    wantsNotes,
    outcomeLabel,
    planLabel,
    canGenerateNotes,
    removableFiles,
    formatBytes,
    isJobExpanded,
    needsAudioDecision,
    collapsedHint,
    retryInfo,
    formatWait,
    JOB_MAX_RETRIES,
    parseGlossaryTerms,
    progressFromJob,
    etaFromJob,
    statusLabel,
    formatLocalDate,
    stripVtt,
    toggleGlossaryTerm,
    levelToBarHeight,
    glossarySelection,
    recordingSyncAction,
  };
}
