const fileInput = document.querySelector('#fileInput');
const dropzone = document.querySelector('#dropzone');
const sourceList = document.querySelector('#sourceList');
const fileCount = document.querySelector('#fileCount');
const rowCount = document.querySelector('#rowCount');
const sheetCount = document.querySelector('#sheetCount');
const syncStatus = document.querySelector('#syncStatus');
const form = document.querySelector('#askForm');
const input = document.querySelector('#questionInput');
const messageList = document.querySelector('#messageList');
const welcomeState = document.querySelector('#welcomeState');
const micButton = document.querySelector('#micButton');
const voiceHint = document.querySelector('#voiceHint');
const loadDemoButton = document.querySelector('#loadDemoButton');
const scopeBar = document.querySelector('#scopeBar');
const scopeLabel = document.querySelector('#scopeLabel');
const previewPanel = document.querySelector('#previewPanel');

const number = (value) => new Intl.NumberFormat().format(Number(value || 0));
const escapeHtml = (value) => String(value ?? '').replace(/[&<>'"]/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[character]));

// Which files questions are limited to. null means every indexed file.
let scope = null;
let previewData = null;
let previewSheet = 0;
let previewRequest = 0;
// Set from /api/status: the largest upload this deployment accepts.
let maxUploadBytes = Infinity;

function renderScope() {
  scopeBar.hidden = !scope;
  if (scope) scopeLabel.textContent = scope.label;
  input.placeholder = scope ? `Ask about ${scope.label}…` : 'Ask about your data…';
  sourceList.querySelectorAll('[data-preview]').forEach((button) => button.parentElement.classList.toggle('selected', Boolean(scope?.ids.includes(Number(button.dataset.preview)))));
}

function setScope(ids, label) {
  scope = ids?.length ? { ids, label } : null;
  renderScope();
}

function renderPreview() {
  previewPanel.hidden = !previewData;
  if (!previewData) return;
  const sheet = previewData.sheets[previewSheet];
  const editCount = previewData.edits.length;
  document.querySelector('#previewDownload').href = `/api/sources/${Number(previewData.id)}/download`;
  document.querySelector('#previewUndo').hidden = !editCount;
  document.querySelector('#previewUndo').textContent = `Undo (${editCount})`;
  document.querySelector('#previewTitle').textContent = previewData.filename;
  document.querySelector('#previewMeta').textContent = `${number(sheet.row_count)} rows · ${sheet.columns.length} columns${sheet.rows.length < sheet.row_count ? ` · showing first ${sheet.rows.length}` : ''}`;
  document.querySelector('#previewTabs').innerHTML = previewData.sheets.length > 1 ? previewData.sheets.map((item, index) => `<button type="button" data-sheet="${index}" class="${index === previewSheet ? 'active' : ''}">${escapeHtml(item.name)}</button>`).join('') : '';
  document.querySelector('#previewTable').innerHTML = `<thead><tr><th>#</th>${sheet.columns.map((column) => `<th>${escapeHtml(column.replaceAll('_', ' '))}</th>`).join('')}</tr></thead><tbody>${sheet.rows.map((row, index) => `<tr><td>${index + 1}</td>${row.map((value) => `<td>${escapeHtml(value)}</td>`).join('')}</tr>`).join('')}</tbody>`;
  document.querySelector('#previewQuestions').innerHTML = previewData.suggestions.map((question) => `<button type="button" data-ask="${escapeHtml(question)}">${escapeHtml(question)}</button>`).join('');
}

function closePreview() {
  previewRequest += 1;
  previewData = null;
  renderPreview();
}

async function openPreview(id) {
  const request = previewRequest += 1;
  try {
    const response = await fetch(`/api/sources/${id}/preview`);
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || 'Could not open the preview');
    if (request !== previewRequest) return false;
    previewData = result;
    previewSheet = 0;
    renderPreview();
    return true;
  } catch (error) {
    syncStatus.textContent = error.message;
    return false;
  }
}

async function selectFile(id) {
  if (!await openPreview(id)) return;
  setScope([id], previewData.filename);
  previewPanel.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function refreshStatus() {
  const [statusResponse, sourcesResponse] = await Promise.all([fetch('/api/status'), fetch('/api/sources')]);
  if (!statusResponse.ok || !sourcesResponse.ok) throw new Error('Could not reach the VoxLayer server');
  const status = await statusResponse.json();
  const sources = await sourcesResponse.json();
  const ids = sources.map((source) => source.id);
  maxUploadBytes = status.max_upload_bytes || Infinity;
  if (status.temporary_storage) {
    document.querySelector('#workspaceLabel').textContent = 'Shared demo';
    document.querySelector('#storageNote').textContent = `Public demo: files up to ${Math.floor(maxUploadBytes / 1048576)} MB are stored temporarily, can be seen and edited by other visitors, and may disappear at any time. With Gemini on, matching rows are sent to Google.`;
  }
  if (scope && !scope.ids.every((id) => ids.includes(id))) scope = null;
  if (previewData && !ids.includes(previewData.id)) closePreview();
  rowCount.textContent = number(status.rows);
  sheetCount.textContent = number(status.sheets);
  fileCount.textContent = number(status.files);
  syncStatus.textContent = status.files ? `${number(status.files)} file${status.files === 1 ? '' : 's'} indexed` : 'Waiting for data';
  sourceList.innerHTML = sources.length ? sources.map((source) => `
    <div class="source-item${scope?.ids.includes(source.id) ? ' selected' : ''}"><button class="source-open" type="button" data-preview="${Number(source.id)}" title="Preview ${escapeHtml(source.filename)} and ask about it"><span class="file-glyph">${escapeHtml(source.filename.split('.').pop().toUpperCase())}</span><div><strong title="${escapeHtml(source.filename)}">${escapeHtml(source.filename)}</strong><small>${source.sheet_count} sheet${source.sheet_count === 1 ? '' : 's'} · ${number(source.row_count)} rows · preview</small></div></button><button class="source-remove" type="button" data-remove="${Number(source.id)}" aria-label="Remove ${escapeHtml(source.filename)}">×</button></div>
  `).join('') : '<div class="empty-source">No files yet.<br />Your sources will appear here.</div>';
  renderScope();
}

async function uploadFiles(files) {
  if (!files.length) return;
  syncStatus.textContent = 'Indexing…';
  let notice = '';
  try {
    // One request per file, so several files together don't exceed the host's request limit.
    const result = { uploaded: [], skipped: [], errors: [] };
    for (const file of [...files]) {
      const reject = (error) => result.errors.push({ filename: file.name, error });
      if (file.size > maxUploadBytes) {
        reject(`larger than ${Math.floor(maxUploadBytes / 1048576)} MB`);
        continue;
      }
      const body = new FormData();
      body.append('files', file);
      try {
        const response = await fetch('/api/upload', { method: 'POST', body });
        const reply = await response.json().catch(() => null); // hosts can answer with a plain-text error page
        if (response.ok && reply) ['uploaded', 'skipped', 'errors'].forEach((key) => result[key].push(...(reply[key] || [])));
        else if (typeof reply?.detail === 'string') reject(reply.detail.replace(`${file.name}: `, ''));
        else reject(response.status === 413 ? 'too large for this server' : `upload failed (HTTP ${response.status})`);
      } catch (error) {
        reject('could not reach the server');
      }
    }
    await refreshStatus();
    if (result.errors.length) notice = `Not indexed: ${result.errors.map((item) => `${item.filename} (${item.error})`).join('; ')}`;
    else if (result.skipped.length && !result.uploaded.length) notice = 'Already indexed';
    if (notice) syncStatus.textContent = notice;
    const added = [...result.uploaded, ...result.skipped];
    if (added.length) {
      await openPreview(added[0].id);
      setScope(added.map((item) => item.id), added.length === 1 ? added[0].filename : `${added.length} uploaded files`);
    }
    input.focus();
  } catch (error) {
    syncStatus.textContent = error.message;
  } finally {
    fileInput.value = '';
  }
}

// Two clicks to remove: the first arms the button, the second deletes.
sourceList.addEventListener('click', async (event) => {
  const opener = event.target.closest('[data-preview]');
  if (opener) return selectFile(Number(opener.dataset.preview));
  const button = event.target.closest('[data-remove]');
  if (!button) return;
  if (!button.classList.contains('armed')) {
    button.classList.add('armed');
    button.textContent = 'Remove?';
    window.setTimeout(() => { button.classList.remove('armed'); button.textContent = '×'; }, 3000);
    return;
  }
  button.disabled = true;
  try {
    const response = await fetch(`/api/sources/${button.dataset.remove}`, { method: 'DELETE' });
    if (!response.ok && response.status !== 404) throw new Error('Could not remove that file');
    await refreshStatus();
  } catch (error) {
    syncStatus.textContent = error.message;
    button.disabled = false;
  }
});

async function loadDemoFiles() {
  loadDemoButton.disabled = true;
  loadDemoButton.textContent = 'Loading demo files…';
  syncStatus.textContent = 'Loading demo data…';
  try {
    const response = await fetch('/api/demo', { method: 'POST' });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || 'Could not load demo data');
    await refreshStatus();
    const demoSales = result.source_ids.length ? Math.min(...result.source_ids) : null;
    if (demoSales) await openPreview(demoSales);
    setScope(result.source_ids, 'demo data');
    loadDemoButton.textContent = result.loaded?.length ? 'Demo files loaded ✓' : 'Demo files already loaded ✓';
  } catch (error) {
    loadDemoButton.textContent = 'Try loading demo again';
    syncStatus.textContent = error.message;
  } finally {
    loadDemoButton.disabled = false;
  }
}

fileInput.addEventListener('change', (event) => uploadFiles(event.target.files));
['dragenter', 'dragover'].forEach((eventName) => dropzone.addEventListener(eventName, (event) => { event.preventDefault(); dropzone.classList.add('dragging'); }));
['dragleave', 'drop'].forEach((eventName) => dropzone.addEventListener(eventName, (event) => { event.preventDefault(); dropzone.classList.remove('dragging'); }));
dropzone.addEventListener('drop', (event) => uploadFiles(event.dataTransfer.files));
loadDemoButton.addEventListener('click', loadDemoFiles);
document.querySelector('#scopeClear').addEventListener('click', () => setScope(null));
document.querySelector('#previewUndo').addEventListener('click', () => {
  if (!scope?.ids.includes(previewData.id) || scope.ids.length > 1) setScope([previewData.id], previewData.filename);
  input.value = 'undo';
  form.requestSubmit();
});
document.querySelector('#previewClose').addEventListener('click', closePreview);
previewPanel.addEventListener('click', (event) => {
  const tab = event.target.closest('[data-sheet]');
  if (tab) { previewSheet = Number(tab.dataset.sheet); renderPreview(); }
  const question = event.target.closest('[data-ask]');
  if (question) {
    // These questions were written for the previewed file, so make sure it is in scope.
    if (!scope?.ids.includes(previewData.id)) setScope([previewData.id], previewData.filename);
    input.value = question.dataset.ask;
    form.requestSubmit();
  }
});

document.querySelectorAll('[data-question]').forEach((button) => button.addEventListener('click', () => {
  input.value = button.dataset.question;
  form.requestSubmit();
}));

function scrollConversation() {
  // Show the latest question with its answer below it; the ask box stays pinned.
  const messages = messageList.querySelectorAll('.chat-message.user');
  messages[messages.length - 1]?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function addMessage(role, content = '') {
  const message = document.createElement('article');
  message.className = `chat-message ${role}`;
  message.innerHTML = content;
  messageList.appendChild(message);
  document.querySelector('#conversation').classList.add('has-messages');
  scrollConversation();
  return message;
}

function renderAnswer(result, assistantMessage) {
  const sources = (result.sources || []).map((source) => `<span class="source-pill">${escapeHtml(source)}</span>`).join('');
  const sourceDetails = (result.source_details || []).map((source) => {
    const records = source.record_ids?.length ? ` · records ${source.record_ids.map(escapeHtml).join(', ')}` : '';
    return `<div class="source-detail"><strong>${escapeHtml(source.filename)}</strong><span>→ ${escapeHtml(source.sheet)} · ${escapeHtml(source.scope || 'source rows')}${records}</span></div>`;
  }).join('');
  let table = '';
  if (result.rows?.length) {
    const columns = result.columns || Object.keys(result.rows[0]);
    table = `<div class="answer-card"><table class="answer-table"><thead><tr>${columns.map((column) => `<th>${escapeHtml(column.replaceAll('_', ' '))}</th>`).join('')}</tr></thead><tbody>${result.rows.map((row) => `<tr>${columns.map((column) => `<td>${escapeHtml(row[column])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  }
  const summary = result.summary || result.answer;
  const differs = summary !== result.answer;
  const summaryLabel = result.ai_used ? 'AI summary' : 'Answer · calculated from your files';
  const aiNotice = result.ai_error ? `<div class="ai-warning">Gemini API unavailable: ${escapeHtml(result.ai_error)}</div>` : (!result.ai_enabled ? '<div class="ai-warning">Add <code>GEMINI_API_KEY</code> to enable Gemini answers and summaries.</div>' : '');
  assistantMessage.innerHTML = `<div class="answer-meta"><span class="spark">✦</span><span>VoxLayer answer</span><span>·</span><span>${escapeHtml(result.latency_ms)} ms</span></div><div class="summary-card"><div class="summary-label">${summaryLabel}</div><p>${escapeHtml(summary)}</p></div>${aiNotice}${differs ? `<div class="grounded-answer"><div class="summary-label">Grounded answer</div><p class="answer-copy">${escapeHtml(result.answer)}</p></div>` : ''}${table}${sourceDetails ? `<div class="sources-used"><div class="summary-label">Sources used</div>${sourceDetails}</div>` : ''}<div class="answer-footer">${sources}<span class="mode">${escapeHtml(result.mode)}</span></div>`;
  scrollConversation();
}

// An edit waiting for "confirm" or "cancel".
let pendingEdit = null;

function renderEdit(result, message) {
  closePendingEdit('Replaced by a newer request.');
  const edit = result.edit;
  const rowsOf = (items) => items.map((item) => `<tr><td>${escapeHtml(item.row)}</td><td>${escapeHtml(String(item.column).replaceAll('_', ' '))}</td><td class="edit-old">${escapeHtml(item.old) || '(blank)'}</td><td class="edit-new">${escapeHtml(item.new) || '(blank)'}</td></tr>`).join('');
  const tableOf = (items) => `<div class="answer-card"><table class="answer-table"><thead><tr><th>Row</th><th>Column</th><th>Now</th><th>New</th></tr></thead><tbody>${rowsOf(items)}</tbody></table></div>`;
  const more = edit.change_count > edit.changes.length ? `<p class="edit-note">…and ${number(edit.change_count - edit.changes.length)} more.</p>` : '';
  const effects = edit.effects.length ? `<div class="summary-label edit-gap">Formulas will also update</div>${tableOf(edit.effects)}${edit.effect_count > edit.effects.length ? `<p class="edit-note">…and ${number(edit.effect_count - edit.effects.length)} more.</p>` : ''}` : '';
  const notes = edit.notes.map((note) => `<div class="ai-warning edit-gap">${escapeHtml(note)}</div>`).join('');
  message.innerHTML = `<div class="summary-card"><div class="summary-label">Check this change · not saved yet</div><p>${escapeHtml(edit.title)}</p></div>${edit.changes.length ? tableOf(edit.changes) : ''}${more}${effects}${notes}<div class="edit-actions"><button type="button" class="edit-confirm">Confirm and save</button><button type="button" class="edit-cancel">Cancel</button><span>${escapeHtml(edit.filename)}${edit.sheet ? ` → ${escapeHtml(edit.sheet)}` : ''} · or say “confirm” / “cancel”</span></div>`;
  pendingEdit = { edit, message };
  message.querySelector('.edit-confirm').addEventListener('click', () => confirmEdit());
  message.querySelector('.edit-cancel').addEventListener('click', () => closePendingEdit('Cancelled. Nothing was changed.'));
  scrollConversation();
}

function closePendingEdit(text) {
  if (!pendingEdit) return;
  const actions = pendingEdit.message.querySelector('.edit-actions');
  pendingEdit = null;
  if (actions) actions.textContent = text;
}

async function confirmEdit() {
  if (!pendingEdit) return;
  const { edit, message } = pendingEdit;
  pendingEdit = null;
  const actions = message.querySelector('.edit-actions');
  actions.textContent = 'Saving…';
  try {
    const response = await fetch('/api/edits/apply', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: edit.token }) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || 'Could not save that change');
    message.querySelector('.summary-label').textContent = 'Saved';
    actions.innerHTML = `<b>✓ Saved</b><a href="/api/sources/${Number(result.source_id)}/download">Download file</a>${edit.changes.length ? '<span>Say “undo” to reverse it</span>' : ''}`;
    await refreshStatus();
    const sheet = previewSheet;
    if (await openPreview(result.source_id)) {
      previewSheet = Math.min(sheet, previewData.sheets.length - 1);
      renderPreview();
      edit.changes.forEach((change) => markChanged(edit.sheet, change));
    }
  } catch (error) {
    actions.textContent = error.message;
  }
}

function markChanged(sheetName, change) {
  const sheet = previewData.sheets[previewSheet];
  if (sheet.name !== sheetName || typeof change.row !== 'number') return;
  const column = sheet.columns.indexOf(change.column);
  document.querySelector('#previewTable').tBodies[0]?.rows[change.row - 1]?.cells[column + 1]?.classList.add('edit-new');
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const question = input.value.trim();
  if (!question) return input.focus();
  const reply = question.toLowerCase().replace(/[^a-z ]/g, '').trim();
  if (pendingEdit && /^(yes|yes please|yeah|yep|confirm|confirmed|yes confirm|confirm and save|save|save it|yes save it|apply|apply it|do it|go ahead|ok|okay)$/.test(reply)) {
    input.value = '';
    confirmEdit();
    return;
  }
  if (pendingEdit && /^(no|no thanks|nope|cancel|cancel it|dont|do not|dont save|discard|stop|never mind|nevermind)$/.test(reply)) {
    input.value = '';
    closePendingEdit('Cancelled. Nothing was changed.');
    return;
  }
  closePendingEdit('Not saved, because you moved on.');
  welcomeState.classList.add('hidden');
  addMessage('user', `<div class="message-label">You</div><p>${escapeHtml(question)}</p>`);
  const assistantMessage = addMessage('assistant', '<div class="loading"><i></i> Searching indexed business data…</div>');
  input.value = '';
  try {
    const response = await fetch('/api/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question, source_ids: scope ? scope.ids : null }) });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Please ask a question between 2 and 1,000 characters.');
    if (result.edit) renderEdit(result, assistantMessage);
    else if (result.mode === 'edit not made') assistantMessage.innerHTML = `<div class="summary-card"><div class="summary-label">No change made</div><p>${escapeHtml(result.answer)}</p></div>`;
    else renderAnswer(result, assistantMessage);
    scrollConversation();
  } catch (error) {
    assistantMessage.innerHTML = `<p class="answer-copy">${escapeHtml(error.message)}</p>`;
  }
});

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (SpeechRecognition) {
  const recognition = new SpeechRecognition();
  recognition.lang = 'en-IN';
  recognition.interimResults = true;
  recognition.continuous = true;
  let listening = false;
  let transcript = '';
  let stopRequested = false;
  let recognitionActive = false;
  let pendingStartMode = null;
  let fnDown = false;
  let fnDownAt = 0;
  let lastFnRelease = 0;
  let keyboardMode = 'button';
  let toggleTapPending = false;
  let silenceTimer = null;
  let heardSpeech = false;
  let discardResults = false;
  const SILENCE_MS = 1800; // pause that counts as "finished speaking"

  // Sends what was heard, exactly once per recording.
  const sendVoiceQuestion = () => {
    window.clearTimeout(silenceTimer);
    if (!heardSpeech) return false;
    heardSpeech = false;
    transcript = '';
    if (input.value.trim().length < 2) return false;
    voiceHint.textContent = 'Voice captured · Sent ·';
    form.requestSubmit();
    return true;
  };
  // Typing and pressing Enter while the mic is on: the question is already sent, so drop the recording.
  form.addEventListener('submit', () => {
    heardSpeech = false;
    transcript = '';
    if (listening || recognitionActive) {
      discardResults = true;
      stopListening();
    }
  });

  micButton.title = 'Start voice input';
  const startListening = (mode = 'button') => {
    if (listening && !stopRequested) return;
    if (recognitionActive) {
      pendingStartMode = mode;
      stopRequested = true;
      try { recognition.stop(); } catch (error) { /* recognition is already stopping */ }
      return;
    }
    transcript = '';
    heardSpeech = false;
    discardResults = false;
    input.value = '';
    stopRequested = false;
    keyboardMode = mode;
    voiceHint.textContent = 'Listening… speak your question';
    micButton.classList.add('listening');
    micButton.setAttribute('aria-pressed', 'true');
    micButton.title = 'Stop listening';
    listening = true;
    try {
      recognition.start();
      recognitionActive = true;
    } catch (error) {
      voiceHint.textContent = 'Could not start microphone ·';
      listening = false;
      stopRequested = false;
      micButton.classList.remove('listening');
      micButton.setAttribute('aria-pressed', 'false');
    }
  };
  const stopListening = () => {
    if (!listening && !recognitionActive) return;
    window.clearTimeout(silenceTimer);
    pendingStartMode = null;
    stopRequested = true;
    listening = false;
    micButton.classList.remove('listening');
    micButton.setAttribute('aria-pressed', 'false');
    micButton.title = 'Start voice input';
    if (heardSpeech) voiceHint.textContent = 'Sending your question…';
    try { recognition.stop(); } catch (error) { /* recognition may already be stopping */ }
  };
  micButton.addEventListener('click', () => (listening ? stopListening() : startListening('button')));
  recognition.addEventListener('result', (event) => {
    if (discardResults || (!listening && !stopRequested)) return;
    let interim = '';
    for (let index = event.resultIndex; index < event.results.length; index += 1) {
      const text = event.results[index][0].transcript;
      if (event.results[index].isFinal) transcript += `${text} `;
      else interim += text;
    }
    const heard = `${transcript}${interim}`.trim();
    if (!heard) return;
    heardSpeech = true;
    input.value = heard;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
    voiceHint.textContent = interim ? `Hearing: ${interim}` : 'Voice captured · pause to send';
    window.clearTimeout(silenceTimer);
    // Holding the shortcut: releasing it sends. Otherwise a pause sends.
    if (listening && keyboardMode !== 'hold') silenceTimer = window.setTimeout(stopListening, SILENCE_MS);
  });
  recognition.addEventListener('error', (event) => {
    const messages = {
      'not-allowed': 'Microphone permission is blocked ·',
      'audio-capture': 'No microphone found ·',
      'no-speech': 'No speech detected · Try again',
      'network': 'Speech service unavailable ·',
    };
    voiceHint.textContent = messages[event.error] || 'Voice input failed · Try again';
    if (['not-allowed', 'audio-capture', 'service-not-allowed'].includes(event.error)) stopRequested = true;
  });
  recognition.addEventListener('end', () => {
    recognitionActive = false;
    if (pendingStartMode) {
      const mode = pendingStartMode;
      pendingStartMode = null;
      window.setTimeout(() => startListening(mode), 0);
      return;
    }
    if (listening && keyboardMode === 'toggle' && !stopRequested) {
      window.setTimeout(() => {
        if (!listening || keyboardMode !== 'toggle' || stopRequested) return;
        try {
          recognition.start();
          recognitionActive = true;
        } catch (error) { /* wait for the next result cycle */ }
      }, 120);
      return;
    }
    listening = false;
    stopRequested = false;
    micButton.classList.remove('listening');
    micButton.setAttribute('aria-pressed', 'false');
    micButton.title = 'Start voice input';
    sendVoiceQuestion();
  });

  const isVoiceKey = (event) => ['Fn', 'FnLeft', 'FnRight', 'Globe'].includes(event.key) || ['Fn', 'FnLeft', 'FnRight', 'Globe'].includes(event.code) || (event.code === 'Space' && event.ctrlKey && event.shiftKey);
  window.addEventListener('keydown', (event) => {
    if (!isVoiceKey(event) || event.repeat || fnDown) return;
    event.preventDefault();
    fnDown = true;
    fnDownAt = Date.now();
    const now = Date.now();
    if (listening && keyboardMode === 'toggle') {
      if (lastFnRelease && now - lastFnRelease < 450) {
        lastFnRelease = 0;
        toggleTapPending = false;
        keyboardMode = 'button';
        stopListening();
      } else {
        toggleTapPending = true;
      }
      return;
    }
    if (!listening && lastFnRelease && now - lastFnRelease < 450) {
      lastFnRelease = 0;
      startListening('toggle');
      return;
    }
    if (!listening) startListening('hold');
  });
  window.addEventListener('keyup', (event) => {
    // Releasing any key of Ctrl+Shift+Space ends the hold, in whatever order they come up.
    const released = isVoiceKey(event) || (fnDown && (event.code === 'Space' || ['Control', 'Shift'].includes(event.key)));
    if (!released || !fnDown) return;
    event.preventDefault();
    fnDown = false;
    const pressDuration = Date.now() - fnDownAt;
    if (keyboardMode === 'hold') {
      keyboardMode = 'button';
      stopListening();
      lastFnRelease = pressDuration < 450 ? Date.now() : 0;
    } else if (keyboardMode === 'toggle' && toggleTapPending) {
      toggleTapPending = false;
      lastFnRelease = Date.now();
    }
  });
  window.addEventListener('blur', () => {
    if (fnDown && keyboardMode === 'hold') stopListening();
    fnDown = false;
  });
} else {
  voiceHint.textContent = 'Voice input needs Chrome or Edge ·';
  micButton.addEventListener('click', () => { input.focus(); input.placeholder = 'Paste your Wispr Flow transcript here…'; });
}

refreshStatus().catch(() => { syncStatus.textContent = 'Server not running'; });
