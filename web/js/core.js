/* ================= Core ================= */
const $ = id => document.getElementById(id);
const KEY_STORE = 'muse2api_key';
const EXT_NOTICE_DISMISS_STORE = 'muse2api_dismiss_ext_notice_1_0_3';
const _qs = new URLSearchParams(location.search);
const _hashQs = new URLSearchParams(location.hash.startsWith('#') ? location.hash.slice(1) : '');
const _urlKey = (_hashQs.get('key') || _qs.get('key') || '').trim();
let KEY = _urlKey || localStorage.getItem(KEY_STORE) || '';
if (_urlKey) {
  try { localStorage.setItem(KEY_STORE, _urlKey); } catch(_) {}
  if (history.replaceState) {
    _qs.delete('key');
    _hashQs.delete('key');
    const _newSearch = _qs.toString() ? '?' + _qs.toString() : '';
    const _newHash = _hashQs.toString() ? '#' + _hashQs.toString() : '';
    history.replaceState(null, '', location.pathname + _newSearch + _newHash);
  }
}
$('key').value = KEY;
$('key').addEventListener('keydown', e => { if (e.key === 'Enter') saveKey(); });
$('dBase').textContent = location.origin + '/v1';
if ($('extensionUpgradeNotice') && localStorage.getItem(EXT_NOTICE_DISMISS_STORE) === '1') {
  $('extensionUpgradeNotice').style.display = 'none';
}
function dismissExtNotice(){
  if ($('extensionUpgradeNotice')) $('extensionUpgradeNotice').style.display = 'none';
  try { localStorage.setItem(EXT_NOTICE_DISMISS_STORE, '1'); } catch(_) {}
}

/* Auth state: controls banner and key input highlight */
let authOK = null;
function setAuth(ok){
  if (authOK === ok) return;
  authOK = ok;
  $('authBanner').classList.toggle('show', !ok);
  $('keyBox').classList.toggle('ok', ok);
  $('keyBox').classList.toggle('miss', !ok);
  $('keyLbl').textContent = ok ? '✓ Logged in' : 'API Key required';
}

function saveKey(){
  KEY = $('key').value.trim();
  localStorage.setItem(KEY_STORE, KEY);
  if (!KEY){ setAuth(false); toast('API Key cleared', 'warn'); return; }
  toast('API Key saved in this browser; it will be used automatically next time', 'ok');
  authOK = null;                 // Force re-evaluation
  refreshAll();
}

function toast(msg, kind){
  const d = document.createElement('div');
  d.className = 'toast ' + (kind || '');
  d.textContent = msg;
  $('toasts').appendChild(d);
  setTimeout(() => { d.style.opacity = '0'; d.style.transition = '.3s'; }, 3600);
  setTimeout(() => d.remove(), 4000);
}

async function api(path, opts){
  opts = opts || {};
  opts.headers = Object.assign({'Content-Type':'application/json'}, opts.headers || {});
  if (KEY) opts.headers['Authorization'] = 'Bearer ' + KEY;
  const r = await fetch(path, opts);
  const txt = await r.text();
  let data; try { data = JSON.parse(txt); } catch(e){ data = null; }
  if (r.status === 401){
    setAuth(false);
    throw new Error('API Key is missing or incorrect');
  }
  setAuth(true);
  if (!r.ok) {
    let msg = '';
    if (data) {
      if (typeof data.detail === 'string') msg = data.detail;
      else if (Array.isArray(data.detail)) msg = data.detail.map(e => e.msg || 'Invalid value').join('; ');
      else if (typeof data.message === 'string') msg = data.message;
      else if (data.error) msg = typeof data.error === 'string' ? data.error : (data.error.message || JSON.stringify(data.error));
    }
    if (!msg && txt) {
      const statusHints = {
        400: 'Invalid request parameters (HTTP 400); please check your input',
        403: 'The server rejected the request (HTTP 403); please check your login state and permissions',
        404: 'Endpoint not found (HTTP 404); possibly a version mismatch — refresh the page or update the server',
        409: 'The account or task is busy; retry later (HTTP 409)',
        405: 'Request method not supported by the server (HTTP 405); refresh the page or update the server',
        413: 'Payload too large (HTTP 413); reduce the amount of data submitted and try again',
        429: 'Too many requests (HTTP 429); please wait a moment and try again',
        500: 'Internal server error (HTTP 500); try again later or check the server logs',
        502: 'The service returned a gateway error (HTTP 502); try again later, and check the server logs if it keeps failing',
        503: 'Service temporarily unavailable (HTTP 503); it may be restarting or overloaded — try again later',
        504: 'Gateway timeout (HTTP 504); the upstream took too long — try again later or adjust the reverse-proxy timeout',
      };
      msg = statusHints[r.status] || ('The service returned an unparseable response (HTTP ' + r.status + '); try again later or check the server logs');
    }
    throw new Error(msg || ('HTTP ' + r.status));
  }
  return data;
}

function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmtBytes(n){
  if (!n && n !== 0) return '—';
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n/1024).toFixed(1) + ' KB';
  return (n/1048576).toFixed(2) + ' MB';
}
function fmtTime(ts){
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2,'0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function ago(ts){
  if (!ts) return 'Never';
  const s = Math.max(0, Math.floor(Date.now()/1000) - ts);
  if (s < 60) return s + 's ago';
  if (s < 3600) return Math.floor(s/60) + ' min ago';
  if (s < 86400) return Math.floor(s/3600) + ' h ago';
  return Math.floor(s/86400) + ' d ago';
}
function cp(el){
  const txt = el.parentElement.innerText.replace(/^(Copy|Sao chép)\n?/, '');
  copyText(txt);
}

/* ================= Tabs ================= */
function goTab(name){
  const b = document.querySelector(`nav.tabs button[data-t="${name}"]`);
  if (b) b.click();
}
function setCookieOpt(opt){
  document.querySelectorAll('.subtab[data-copt]').forEach(b => {
    const on = b.dataset.copt === opt;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  document.querySelectorAll('.copt-panel[data-copt-panel]').forEach(p => {
    p.classList.toggle('active', p.dataset.coptPanel === opt);
  });
  document.querySelectorAll('.copt-meta[data-copt-meta]').forEach(m => {
    m.classList.toggle('active', m.dataset.coptMeta === opt);
  });
  if (opt === 'cli' && $('inBase')) $('cmdText').textContent = buildCmd($('inBase').value);
}
document.querySelectorAll('nav.tabs button').forEach(b => {
  b.onclick = () => {
    closeMediaPreview();
    document.querySelectorAll('nav.tabs button').forEach(x => x.classList.remove('active'));
    document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
    b.classList.add('active');
    $('tab-' + b.dataset.t).classList.add('active');
    if (b.dataset.t === 'tasks') loadTasks();
    if (b.dataset.t === 'media') loadMedia();
    if (b.dataset.t === 'cookie') $('cmdText').textContent = buildCmd($('inBase').value);
  };
});
(() => {
  const hdr = document.querySelector('body > header');
  if (!hdr) return;
  const sync = () => document.documentElement.style.setProperty('--header-h', Math.ceil(hdr.getBoundingClientRect().height) + 'px');
  sync();
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(sync).observe(hdr);
  window.addEventListener('resize', sync);
})();

/* ================= Connection Info / API Key ================= */
let realKey = '';
let keyShown = false;
let qsKeyShown = false;
let activeToolTab = 'claude';
const QS_HIDE_STORE = 'muse2api_hide_qs';

function initQuickStart(){
  const card = $('qsCard');
  if (!card) return;
  try {
    if (localStorage.getItem(QS_HIDE_STORE) === '1') card.style.display = 'none';
  } catch(_) {}
}
function dismissQuickStart(){
  if ($('qsCard')) $('qsCard').style.display = 'none';
  try { localStorage.setItem(QS_HIDE_STORE, '1'); } catch(_) {}
}
function showQuickStart(){
  if ($('qsCard')) $('qsCard').style.display = '';
  try { localStorage.removeItem(QS_HIDE_STORE); } catch(_) {}
  goTab('pool');
}
initQuickStart();

function syncQuickStart(){
  const base = ($('inBase') && $('inBase').value) || (location.origin + '/v1');
  if ($('qsBase')) $('qsBase').value = base;
  if ($('qsKey')) $('qsKey').value = qsKeyShown ? realKey : maskKey(realKey);
  if ($('qsKeyEye')) $('qsKeyEye').textContent = qsKeyShown ? 'Hide' : 'Show';
  renderToolConfig();
}
function toggleQsKey(){ qsKeyShown = !qsKeyShown; syncQuickStart(); }
async function copyQsKey(){ await copyText(realKey); }

function setToolTab(tool){
  activeToolTab = tool || 'claude';
  document.querySelectorAll('.subtab[data-tool]').forEach(b => {
    b.classList.toggle('active', b.dataset.tool === activeToolTab);
  });
  renderToolConfig();
}

function renderToolConfig(){
  const el = $('toolSnippet');
  const noteEl = $('toolNote');
  if (!el) return;
  const baseV1 = (($('inBase') && $('inBase').value) || (location.origin + '/v1')).replace(/\/+$/, '');
  const root = baseV1.replace(/\/v1$/i, '');
  const showReal = Boolean($('toolShowRealKey') && $('toolShowRealKey').checked);
  const keyVal = (showReal && realKey) ? realKey : 'YOUR_MUSEAPI_KEY';

  let note = '';
  let snippet = '';
  if (activeToolTab === 'claude') {
    note = t('Claude Code connects to Anthropic Messages API (/v1/messages) with full tool calling.');
    snippet =
`# macOS / Linux / WSL2 (bash/zsh)
export ANTHROPIC_BASE_URL="${root}"
export ANTHROPIC_API_KEY="${keyVal}"
export ANTHROPIC_MODEL="claude-sonnet-4-5"
claude

# Windows PowerShell
$env:ANTHROPIC_BASE_URL="${root}"
$env:ANTHROPIC_API_KEY="${keyVal}"
$env:ANTHROPIC_MODEL="claude-sonnet-4-5"
claude`;
  } else if (activeToolTab === 'codex') {
    note = t('OpenAI Codex CLI uses the Responses API (/v1/responses). Save the config below into ~/.codex/config.toml.');
    snippet =
`# ~/.codex/config.toml
model = "gpt-5-codex"
model_provider = "museapi"

[model_providers.museapi]
name = "MuseAPI Local Gateway"
base_url = "${baseV1}"
env_key = "MUSEAPI_KEY"
wire_api = "responses"

# Run in terminal:
# macOS / Linux / WSL2: export MUSEAPI_KEY="${keyVal}" && codex
# Windows PowerShell:   $env:MUSEAPI_KEY="${keyVal}"; codex`;
  } else if (activeToolTab === 'cline') {
    note = t('For VS Code & Cursor: install the Cline or Roo Code extension so all requests stay 100% local on 127.0.0.1 (Cursor Override Base URL routes through Cursor cloud servers).');
    snippet =
`API Provider: OpenAI Compatible
Base URL:     ${baseV1}
API Key:      ${keyVal}
Model ID:     muse-spark`;
  } else {
    note = t('Works with OpenCode, Aider, and any OpenAI Chat Completions client.');
    snippet =
`# OpenCode / Aider / OpenAI-compatible CLI
export OPENAI_BASE_URL="${baseV1}"
export OPENAI_API_KEY="${keyVal}"

# Example with Aider:
aider --model openai/muse-spark --openai-api-base "${baseV1}" --openai-api-key "${keyVal}"`;
  }
  if (noteEl) noteEl.textContent = note;
  el.textContent = snippet;
}

async function copyToolSnippet(){
  const el = $('toolSnippet');
  if (el) await copyText(el.textContent);
}

async function loadApikey(){
  try{
    const d = await api('/admin/apikey');
    realKey = d.api_key || '';
    $('inBase').value = d.base_url || (location.origin + '/v1');
    renderKey();
    fillExtFields(d.base_url);
    $('cmdText').textContent = buildCmd(d.base_url);
    syncQuickStart();
  }catch(e){
    $('inBase').value = location.origin + '/v1';
    fillExtFields(location.origin);
    $('cmdText').textContent = '(Enter the API Key in the top-right corner first; the full command will be generated here)';
    syncQuickStart();
  }
}

function maskKey(k){
  if (!k) return '';
  return k.length <= 14 ? k : k.slice(0, 8) + '••••••••••••••' + k.slice(-4);
}
function renderKey(){
  $('inKey').value = keyShown ? realKey : maskKey(realKey);
  $('keyEye').textContent = keyShown ? 'Hide' : 'Show';
  syncQuickStart();
}
function toggleKey(){ keyShown = !keyShown; renderKey(); }

function buildCmd(baseUrl){
  const root = (baseUrl || location.origin).replace(/\/v1\/?$/, '').replace(/\/+$/, '');
  return `python get_muse_cookie.py --base ${root} --key ${realKey || 'YOUR_API_KEY'} --label muse-01`;
}

async function copyText(v){
  if (!v) return toast('Nothing to copy', 'warn');
  try{
    await navigator.clipboard.writeText(v);
    toast('Copied to clipboard', 'ok');
  }catch(e){
    const ta = document.createElement('textarea');   // Fallback when not on HTTPS
    ta.value = v; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast('Copied to clipboard', 'ok'); }
    catch(_){ toast('Copy failed; please select and copy manually', 'warn'); }
    ta.remove();
  }
}
async function copyEl(id){ await copyText($(id).value); }
async function copyKey(){ await copyText(realKey); }
async function copyCmd(){ await copyText($('cmdText').textContent); }
async function copyExKey(){ await copyText($('exKey').value); }

/* Extension setup: populate BASE URL / API Key copy inputs */
function fillExtFields(baseUrl){
  const root = (baseUrl || location.origin)
    .replace(/\/v1\/?$/i, '').replace(/\/+$/, '');
  if ($('exBase')) $('exBase').value = root;
  if ($('exKey')) $('exKey').value = realKey || '';
}
async function loadExtFiles(){
  const el = $('extFiles');
  if (!el) return;
  el.textContent = 'Loading…';
  try{
    const d = await api('/admin/extension/files');
    const files = d.files || [];
    el.innerHTML = files.length
      ? `Contains ${files.length} files: ` + files.map(f => `<code>${esc(f)}</code>`).join(', ')
      : '(Extension folder is empty; please check the deployment)';
  }catch(e){
    el.textContent = 'Failed to load: ' + e.message;
  }
}

async function rotateKey(){
  if (!confirm('Regenerate the API Key?\n\nThe old key stops working immediately; downstream projects already using it must be updated, or they will get 401 errors.')) return;
  try{
    const d = await api('/admin/apikey/rotate', {method:'POST'});
    realKey = d.api_key;
    KEY = d.api_key;
    localStorage.setItem(KEY_STORE, KEY);
    $('key').value = KEY;
    keyShown = true; renderKey();
    fillExtFields($('inBase').value);
    $('cmdText').textContent = buildCmd($('inBase').value);
    toast('New key generated and active immediately; this page has been updated', 'ok');
  }catch(e){ toast('Generation failed: ' + e.message, 'bad'); }
}
