/* ================= Quota Display ================= */
function quotaBadge(a){
  const q = a.quota;
  if (!q || !q.found){
    return '<span class="badge mute" title="Not checked yet. Click &quot;Quota&quot; under Actions to query live">Unchecked</span>';
  }
  const pct = (q.weekly_used_pct != null) ? q.weekly_used_pct : null;
  const cls = pct == null ? 'info' : pct < 50 ? 'ok' : pct < 80 ? 'warn' : 'bad';
  const plan = (q.plan || '').replace(/\s*plan\s*$/i, '') || '—';
  let title = `Plan: ${q.plan || '?'}`;
  if (q.weekly_reset) title += `\nWeekly limit resets: ${q.weekly_reset}`;
  if (pct != null) title += `\nWeekly usage: ${pct}% used`;
  if (q.extra_left) title += `\nExtra tokens: ${q.extra_left} left (${q.extra_used_pct ?? '?'}% used)`;
  if (q.checked_at) title += `\nChecked at: ${fmtTime(q.checked_at)}`;
  if (q.checked_at && Date.now()/1000 - q.checked_at > 3600) title += '\nQuota data is over 1 hour old; please re-check';
  const main = pct != null ? `${plan} · ${pct}% used` : plan;
  const age = q.checked_at ? `<div class="mono" style="font-size:10px;color:var(--muted);margin-top:2px">checked ${ago(q.checked_at)}</div>` : '';
  const sub = (q.extra_left ? `<div class="mono" style="font-size:11px;color:var(--muted);margin-top:2px">+${esc(q.extra_left)}</div>` : '') + age;
  return `<span class="badge ${cls}" title="${esc(title)}">${esc(main)}</span>${sub}`;
}

async function queryQuota(aid, btn){
  if (_busyQuota.has(aid)) return;
  _busyQuota.add(aid);
  if (btn){ btn.disabled = true; const sp = btn.querySelector('span'); if (sp) sp.textContent = 'Checking…'; }
  try{
    const q = await api(`/admin/accounts/${aid}/quota`, {method:'POST'});
    if (q.found){
      const extra = q.extra_left ? `, extra left ${q.extra_left}` : '';
      toast(`Quota: ${q.plan || '?'}, weekly usage ${q.weekly_used_pct ?? '?'}% used${extra}`, 'ok');
    }else{
      toast('No quota data found in the settings panel (the page structure may have changed)', 'warn');
    }
  }catch(e){
    toast('Quota check failed: ' + e.message, 'bad');
  }finally{
    _busyQuota.delete(aid);
    loadPool();
  }
}

/* ================= Expiry Display ================= */
function expiryBadge(a){
  const ts = a && a.expires_at;
  if (!ts) return '<span class="badge mute" title="No expiry recorded">Unknown</span>';
  const est = a.expires_estimated
    ? ' (estimated from the ~2-day hatch_vml lifetime; exact expiry not available)'
    : ' (measured hatch_vml expiry)';
  const left = ts - Math.floor(Date.now() / 1000);
  if (left <= 0) return `<span class="badge bad" title="Expired at ${fmtTime(ts)}${est}">Expired</span>`;
  const days = left / 86400;
  // Keep one decimal place so 1.9 days is not shown as 1 day
  const txt = days >= 1
    ? `${days >= 10 ? Math.round(days) : days.toFixed(1)} d left`
    : `${Math.max(1, Math.floor(left / 3600))} h left`;
  const cls = days < 1 ? 'bad' : days < 3 ? 'warn' : 'ok';
  return `<span class="badge ${cls}" title="Expires at: ${fmtTime(ts)}${est}">${txt}</span>`;
}

/* ================= Account Pool ================= */
let accounts = [];
let _lastPoolSnap = '';
const _autoLoginBusy = new Set();
const _busyTest = new Set();
const _busyKeepalive = new Set();
const _busyQuota = new Set();

function authBadge(a){
  const au = a && a.auth;
  if (!au || !au.configured) return '';
  if (au.mode === 'gmail_imap'){
    return `<div class="mono ellip proxy-summary" title="Local Gmail IMAP Auto-OTP">Auto-OTP · ${esc(au.email_masked || '')}</div>`;
  }
  return '<div class="mono ellip proxy-summary">Manual-Once</div>';
}

function proxyStatus(account){
  if (!account.proxy) return '';
  const status = account.proxy_status;
  const label = !status?.checked_at ? 'Proxy untested'
    : status.proxy_reachable === true ? 'Proxy reachable'
    : status.proxy_reachable === false ? 'Proxy failed' : 'Proxy unconfirmed';
  const title = status?.checked_at ? fmtTime(status.checked_at) : '';
  return '<div class="proxy-summary" title="' + esc(title) + '">' + esc(t(label)) + '</div>';
}

async function loadPool(isBackground = false){
  try{
    const d = await api('/admin/accounts');
    accounts = d.accounts || [];
    const st = d.stats || {};
    $('sTotal').textContent = st.total ?? accounts.length;
    $('sOk').textContent    = st.healthy ?? 0;
    $('sBad').textContent   = st.error ?? 0;
    $('sDis').textContent   = st.disabled ?? 0;
    $('poolCount').textContent = accounts.length;
    $('pAcc').className = 'pill ' + (accounts.length ? 'on' : 'off');
    $('pAcc').innerHTML = `<span class="led"></span>Accounts <b>${accounts.length}</b>`;

    // Warn about expired or soon-to-expire accounts (hatch_vml ~2-day lifetime)
    const now = Math.floor(Date.now() / 1000);
    const soon = accounts.filter(a => a.enabled && a.expires_at &&
                                      a.expires_at - now < 12 * 3600);
    const bar = $('expWarn');
    if (soon.length){
      const dead = soon.filter(a => a.expires_at <= now).length;
      const names = soon.slice(0, 4).map(a => esc(a.label)).join(', ') +
                    (soon.length > 4 ? ` and ${soon.length} in total` : '');
      $('expWarnText').innerHTML = dead
        ? `⚠️ <b>${dead} account(s) expired</b>${soon.length - dead ? `, ${soon.length - dead} more expiring soon (${names})` : ` (${names})`}. ` +
          `Expired accounts cannot generate; please log in again (about 30 seconds).`
        : `⏳ <b>${names}</b> expire(s) in less than 12 hours. muse.ai sessions expire in about 2 days and are not extended by use; ` +
          `log in again now to avoid sudden failures during generation.`;
      bar.style.display = '';
    }else{
      bar.style.display = 'none';
    }

    if (isBackground && document.querySelector('#poolBody .more-menu.open')) {
      return;
    }

    const snap = JSON.stringify([accounts, [..._autoLoginBusy], [..._busyTest], [..._busyKeepalive], [..._busyQuota]]);
    if (isBackground && snap === _lastPoolSnap) {
      return;
    }
    _lastPoolSnap = snap;

    if (!accounts.length){
      $('poolBody').innerHTML = '<tr><td colspan="10" class="empty">No accounts yet. Go to the "Get Cookies" tab and import one in three steps</td></tr>';
      return;
    }
    $('poolBody').innerHTML = accounts.map(a => {
      const ok = a.ok;
      const badge = !a.enabled ? '<span class="badge mute">Disabled</span>'
                  : ok === true  ? '<span class="badge ok">● Healthy</span>'
                  : ok === false ? '<span class="badge bad">● Error</span>'
                  : '<span class="badge warn">○ Untested</span>';
      const miss = a.essential_ok ? '' : ' <span class="badge bad" title="Core cookies missing; cannot generate">Missing core</span>';
      const autoBusy = _autoLoginBusy.has(a.id);
      const testBusy = _busyTest.has(a.id);
      const kaBusy = _busyKeepalive.has(a.id);
      const quotaBusy = _busyQuota.has(a.id);
      const autoBtn = (a.auth && a.auth.mode === 'gmail_imap')
        ? `<button class="ghost mini act-btn" ${autoBusy ? 'disabled' : ''} data-act="auto-login" data-aid="${esc(a.id)}" title="Auto-login via local Gmail IMAP OTP"><span>${autoBusy ? 'Logging in…' : 'Auto-login'}</span></button>`
        : '';
      return `<tr>
        <td><b data-no-i18n>${esc(a.label)}</b><div class="mono ellip proxy-summary" title="${esc(a.proxy?.server || 'Default network')}">${esc(a.proxy?.server || 'Default network')}</div>${proxyStatus(a)}${authBadge(a)}</td>
        <td class="mono" data-no-i18n>${esc(a.id)}</td>
        <td>${badge}${miss}</td>
        <td>${expiryBadge(a)}</td>
        <td>${quotaBadge(a)}</td>
        <td><label class="switch" title="${a.enabled ? 'Click to disable' : 'Click to enable'}"><input type="checkbox" ${a.enabled ? 'checked' : ''} data-toggle-acc="${esc(a.id)}"><span class="slider"></span></label></td>
        <td class="mono">${a.cookie_count}</td>
        <td class="mono" title="${a.last_used ? fmtTime(a.last_used) : ''}">${ago(a.last_used)}</td>
        <td class="mono ellip" title="${esc(a.note||'')}">${esc(a.note || '—')}</td>
        <td><div class="acts">
          <button class="ghost mini act-btn" ${testBusy ? 'disabled' : ''} data-act="test" data-aid="${esc(a.id)}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg><span>${testBusy ? 'Testing…' : 'Test'}</span></button>
          ${autoBtn}
          <button class="ghost mini act-btn" ${kaBusy ? 'disabled' : ''} data-act="keepalive" data-aid="${esc(a.id)}" title="Silently refresh the session token and expiry"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg><span>${kaBusy ? 'Renewing…' : 'Keep alive'}</span></button>
          <button class="ghost mini act-btn" ${quotaBusy ? 'disabled' : ''} data-act="quota" data-aid="${esc(a.id)}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg><span>${quotaBusy ? 'Checking…' : 'Quota'}</span></button>
          <div class="more-wrap">
            <button class="ghost mini more-trigger" type="button" aria-label="More actions" aria-expanded="false" onclick="toggleRowMenu(event, this)">···</button>
            <div class="more-menu" role="menu">
              <button type="button" role="menuitem" data-act="auth" data-aid="${esc(a.id)}">Auto-login config</button>
              <button type="button" role="menuitem" data-act="proxy" data-aid="${esc(a.id)}">Proxy</button>
              <button type="button" role="menuitem" data-act="rename" data-aid="${esc(a.id)}">Rename</button>
              <button type="button" role="menuitem" data-act="cookies" data-aid="${esc(a.id)}">Update cookies</button>
              <div class="menu-sep"></div>
              <button type="button" role="menuitem" class="danger-item" data-act="delete" data-aid="${esc(a.id)}">Delete</button>
            </div>
          </div>
        </div></td>
      </tr>`;
    }).join('');
  }catch(e){
    $('poolBody').innerHTML = authOK === false
      ? '<tr><td colspan="10" class="empty">🔑 Enter the API Key in the top-right corner and click "Save" first</td></tr>'
      : `<tr><td colspan="10" class="empty">Failed to load: ${esc(e.message)}</td></tr>`;
  }
}

$('poolBody').addEventListener('change', e => {
  const chk = e.target.closest('input[data-toggle-acc]');
  if (!chk) return;
  toggleAcc(chk.dataset.toggleAcc, chk.checked);
});
$('poolBody').addEventListener('click', e => {
  const btn = e.target.closest('[data-act][data-aid]');
  if (!btn) return;
  const aid = btn.dataset.aid;
  const act = btn.dataset.act;
  const acc = accounts.find(x => x.id === aid);
  const label = acc ? acc.label : aid;
  if (btn.closest('.more-menu')) closeRowMenus();
  if (act === 'test') testAcc(aid, btn);
  else if (act === 'auto-login') triggerAutoLogin(aid, btn);
  else if (act === 'keepalive') keepaliveOne(aid, btn);
  else if (act === 'quota') queryQuota(aid, btn);
  else if (act === 'auth') openAuth(aid);
  else if (act === 'proxy') openProxy(aid);
  else if (act === 'rename') renameAcc(aid, label);
  else if (act === 'cookies') updateCookies(aid);
  else if (act === 'delete') delAcc(aid, label);
});

function closeRowMenus(){
  document.querySelectorAll('.more-menu.open').forEach(m => m.classList.remove('open'));
  document.querySelectorAll('.more-trigger[aria-expanded="true"]').forEach(b => b.setAttribute('aria-expanded', 'false'));
}
function toggleRowMenu(ev, btn){
  ev.stopPropagation();
  const menu = btn.nextElementSibling;
  const wasOpen = menu.classList.contains('open');
  closeRowMenus();
  if (wasOpen) return;
  menu.classList.add('open');
  btn.setAttribute('aria-expanded', 'true');
  const r = btn.getBoundingClientRect();
  const mw = menu.offsetWidth || 142;
  const mh = menu.offsetHeight || 160;
  let left = r.right - mw;
  if (left < 8) left = 8;
  let top = r.bottom + 6;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
}
document.addEventListener('click', closeRowMenus);
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeRowMenus(); });
window.addEventListener('scroll', closeRowMenus, true);

async function addAccount(fromManual){
  const labelEl = $(fromManual ? 'mLabel' : 'newLabel');
  const ckEl    = $(fromManual ? 'mCookie' : 'newCookie');
  const label = labelEl.value.trim();
  const raw = ckEl.value.trim();
  if (!raw) return toast('Please paste a cookie first', 'warn');
  const lines = raw.split('\n').map(s => s.trim()).filter(Boolean);
  const body = (lines.length > 1) ? {batch: raw} : {label: label, cookie_header: raw};
  try{
    const r = await api('/admin/accounts', {method:'POST', body: JSON.stringify(body)});
    if (r.warning) toast(r.warning, 'warn');
    else toast(`Imported ${r.count} account(s)`, 'ok');
    ckEl.value = ''; labelEl.value = '';
    loadPool();
  }catch(e){ toast('Import failed: ' + e.message, 'bad'); }
}

async function testAcc(id, btn){
  if (_busyTest.has(id)) return;
  _busyTest.add(id);
  if (btn){ btn.disabled = true; const sp = btn.querySelector('span'); if (sp) sp.textContent = 'Testing…'; }
  toast('Opening muse.ai to verify the session…');
  try{
    const r = await api(`/admin/accounts/${id}/test`, {method:'POST'});
    const quotaStatus = r.quota_error ? `; quota read failed: ${r.quota_error}` : r.quota ? `; quota refreshed: ${r.quota.weekly_used_pct ?? '?'}%` : '';
    toast((r.ok ? '✓ ' : '✗ ') + r.message + quotaStatus, r.ok && !r.quota_error ? 'ok' : 'warn');
  }catch(e){ toast('Test failed: ' + e.message, 'bad'); }
  finally{
    _busyTest.delete(id);
    loadPool();
  }
}

let proxyAccountId = null;
let proxyBusy = false;
function updateProxyMode(){
  const enabled = $('proxyMode').value === 'proxy';
  $('proxyFields').hidden = !enabled;
  for (const id of ['proxyServer', 'proxyUsername', 'proxyPassword']) $(id).disabled = !enabled || proxyBusy;
  $('proxyServer').required = enabled;
  $('proxyMode').disabled = proxyBusy;
  $('proxySave').disabled = proxyBusy;
  const saved = accounts.find(a => a.id === proxyAccountId)?.proxy;
  $('proxyRemove').disabled = proxyBusy || !saved;
  $('proxyTest').disabled = proxyBusy || !enabled || !$('proxyServer').value.trim();
}
function proxyHasChanges(){
  const saved = accounts.find(a => a.id === proxyAccountId)?.proxy;
  if ($('proxyMode').value !== (saved ? 'proxy' : 'default')) return true;
  return !!saved && ($('proxyServer').value.trim() !== saved.server
    || $('proxyUsername').value !== (saved.username || '') || !!$('proxyPassword').value);
}
function openProxy(id){
  const account = accounts.find(a => a.id === id);
  if (!account) return;
  proxyAccountId = id;
  proxyBusy = false;
  $('proxyForm').reset();
  $('proxyMode').value = account.proxy ? 'proxy' : 'default';
  $('proxyServer').value = account.proxy?.server || '';
  $('proxyUsername').value = account.proxy?.username || '';
  $('proxyError').textContent = '';
  $('proxyResult').textContent = '';
  updateProxyMode();
  $('proxyDialog').showModal();
  $(account.proxy ? 'proxyServer' : 'proxyMode').focus();
}
$('proxyDialog').addEventListener('close', () => {
  $('proxyForm').reset();
  proxyAccountId = null;
  proxyBusy = false;
});
$('proxyMode').addEventListener('change', updateProxyMode);
$('proxyForm').addEventListener('input', () => {
  $('proxyResult').textContent = '';
  $('proxyError').textContent = '';
  updateProxyMode();
});
async function saveProxy(remove){
  const id = proxyAccountId;
  if (!id || proxyBusy) return;
  let proxy = null;
  if (!remove && $('proxyMode').value === 'proxy'){
    proxy = {server: $('proxyServer').value.trim(), username: $('proxyUsername').value};
    if ($('proxyPassword').value) proxy.password = $('proxyPassword').value;
  }
  proxyBusy = true;
  updateProxyMode();
  $('proxyError').textContent = '';
  $('proxyResult').textContent = '';
  try{
    await api('/admin/accounts/' + encodeURIComponent(id), {method:'PATCH', body:JSON.stringify({proxy})});
    if (proxyAccountId === id) $('proxyDialog').close();
    toast(proxy ? 'Proxy saved; applies to the next request' : 'Proxy removed; default network restored', 'ok');
    await loadPool();
  }catch(e){
    if (proxyAccountId === id) $('proxyError').textContent = e.message;
  }finally{
    if (proxyAccountId === id) { proxyBusy = false; updateProxyMode(); }
  }
}
async function testProxy(){
  const id = proxyAccountId;
  if (!id || proxyBusy) return;
  $('proxyError').textContent = '';
  if (!$('proxyServer').value.trim()) {
    $('proxyError').textContent = 'Enter a proxy URL';
    return;
  }
  const proxy = {server: $('proxyServer').value.trim(), username: $('proxyUsername').value};
  if ($('proxyPassword').value) proxy.password = $('proxyPassword').value;
  proxyBusy = true;
  updateProxyMode();
  $('proxyResult').textContent = 'Checking egress and Muse session through the entered proxy…';
  try{
    const r = await api('/admin/accounts/' + encodeURIComponent(id) + '/proxy/test', {method:'POST', body:JSON.stringify({proxy})});
    const label = value => value === true ? 'confirmed' : value === false ? 'failed' : 'unconfirmed';
    const lines = ['Proxy connectivity: ' + label(r.proxy_reachable)];
    if (r.exit_ip) lines.push('Egress IP: ' + r.exit_ip);
    if ('session_ok' in r) lines.push('Muse session: ' + label(r.session_ok));
    if (r.workspace_status) lines.push('Workspace status: ' + r.workspace_status);
    if (r.message) lines.push(r.message);
    if (proxyAccountId === id) {
      $('proxyResult').textContent = lines.join('\n');
      $('proxyResult').style.color = r.ok ? 'var(--ok)' : 'var(--warn)';
    }
    await loadPool();
  }catch(e){
    if (proxyAccountId === id) {
      $('proxyResult').textContent = '';
      $('proxyError').textContent = e.message;
    }
  }finally{
    if (proxyAccountId === id) { proxyBusy = false; updateProxyMode(); }
  }
}
$('proxyForm').addEventListener('submit', event => { event.preventDefault(); saveProxy(false); });
$('proxyRemove').addEventListener('click', () => saveProxy(true));
$('proxyTest').addEventListener('click', testProxy);

async function keepaliveOne(id, btn){
  if (_busyKeepalive.has(id)) return;
  _busyKeepalive.add(id);
  if (btn){ btn.disabled = true; const sp = btn.querySelector('span'); if (sp) sp.textContent = 'Renewing…'; }
  toast('Silently renewing the session for this account…');
  try{
    const r = await api(`/admin/accounts/${id}/keepalive`, {method:'POST'});
    toast(r.ok ? '✓ Keep-alive succeeded; new expiry updated' : `✗ Keep-alive failed: ${r.error || 'unknown error'}`, r.ok ? 'ok' : 'bad');
  }catch(e){ toast('Keep-alive failed: ' + e.message, 'bad'); }
  finally{
    _busyKeepalive.delete(id);
    loadPool();
  }
}

async function keepaliveAll(){
  const btn = $('btnKeepaliveAll');
  if (btn) { btn.disabled = true; btn.innerText = 'Keeping alive…'; }
  toast('Waking the headless browser to silently renew and keep the account pool alive…', 'warn');
  try{
    const r = await api('/admin/accounts/keepalive?force=true', {method:'POST'});
    if (r.status === 'busy') {
      toast('A keep-alive job is already running in the background; check back shortly', 'warn');
    } else {
      toast(`✓ Kept ${r.refreshed_count || 0} account(s) alive, skipped ${r.skipped_count || 0}`, 'ok');
    }
    loadPool();
  }catch(e){ toast('Keep-alive failed: ' + e.message, 'bad'); }
  finally{
    if (btn) { btn.disabled = false; btn.innerText = '⚡ Keep all accounts alive now'; }
  }
}

async function toggleAcc(id, enabled){
  try{
    await api(`/admin/accounts/${id}`, {method:'PATCH', body: JSON.stringify({enabled})});
    toast(enabled ? 'Enabled' : 'Disabled', 'ok'); loadPool();
  }catch(e){ toast('Operation failed: ' + e.message, 'bad'); }
}

async function renameAcc(id, old){
  const label = prompt('New account label:', old);
  if (label === null || !label.trim()) return;
  try{
    await api(`/admin/accounts/${id}`, {method:'PATCH', body: JSON.stringify({label: label.trim()})});
    toast('Label updated', 'ok'); loadPool();
  }catch(e){ toast('Rename failed: ' + e.message, 'bad'); }
}

async function updateCookies(id){
  const v = prompt('Paste the latest cookie string for this account:');
  if (!v || !v.trim()) return;
  try{
    const r = await api(`/admin/accounts/${id}/cookies`, {method:'POST', body: JSON.stringify({cookie_header: v.trim()})});
    toast(`Cookies updated (${r.cookie_count})`, 'ok'); loadPool();
  }catch(e){ toast('Update failed: ' + e.message, 'bad'); }
}

async function delAcc(id, label){
  if (!confirm(`Delete account "${label}"? This cannot be undone.`)) return;
  try{
    await api(`/admin/accounts/${id}`, {method:'DELETE'});
    toast('Deleted', 'ok'); loadPool();
  }catch(e){ toast('Delete failed: ' + e.message, 'bad'); }
}

/* ================= Local Auto-Login Config (Gmail IMAP OTP) ================= */
let _authAid = null;

function toggleAuthFields(){
  const mode = $('authMode').value;
  $('authGmailFields').style.display = mode === 'gmail_imap' ? '' : 'none';
  $('authTestBtn').style.display = mode === 'gmail_imap' ? '' : 'none';
  $('authSaveLoginBtn').style.display = mode === 'gmail_imap' ? '' : 'none';
}

function openNewGmailAuth(){
  _authAid = null;
  $('authTitle').textContent = 'Add Gmail Auto-Login Account';
  $('authLabelRow').style.display = '';
  $('authLabel').value = '';
  $('authMode').value = 'gmail_imap';
  $('authMode').disabled = true;
  $('authEmail').value = '';
  $('authAppPass').value = '';
  $('authAppPass').placeholder = '16-character App Password';
  $('authImapHost').value = 'imap.gmail.com';
  $('authImapPort').value = '993';
  $('authAutoRelogin').checked = true;
  $('authRemoveBtn').style.display = 'none';
  $('authStatusMsg').textContent = '';
  toggleAuthFields();
  $('authDialog').showModal();
  $('authLabel').focus();
}

function openAuth(aid){
  const acc = accounts.find(x => x.id === aid);
  const au = (acc && acc.auth) || {};
  _authAid = aid;
  $('authTitle').textContent = `Auto-login config · ${(acc && acc.label) || aid}`;
  $('authLabelRow').style.display = 'none';
  $('authMode').disabled = false;
  $('authMode').value = au.mode || 'manual_once';
  $('authEmail').value = '';
  $('authEmail').placeholder = au.email_masked || 'example@gmail.com';
  $('authAppPass').value = '';
  $('authAppPass').placeholder = au.has_app_password ? 'Saved password (leave blank to keep)' : '16-character App Password';
  $('authImapHost').value = au.imap_host || 'imap.gmail.com';
  $('authImapPort').value = String(au.imap_port || 993);
  $('authAutoRelogin').checked = au.auto_relogin !== false;
  $('authRemoveBtn').style.display = au.configured ? '' : 'none';
  $('authStatusMsg').textContent = au.last_error ? `Last error: ${au.last_error}` : '';
  toggleAuthFields();
  $('authDialog').showModal();
  $('authMode').focus();
}

async function testAuthImap(){
  const msg = $('authStatusMsg');
  msg.textContent = 'Testing Gmail IMAP connection…';
  try{
    const body = {
      email: $('authEmail').value.trim(),
      app_password: $('authAppPass').value.trim(),
      imap_host: $('authImapHost').value.trim() || 'imap.gmail.com',
      imap_port: Number($('authImapPort').value || 993),
    };
    const path = _authAid ? `/admin/accounts/${_authAid}/auth/test-imap` : '/admin/auth/test-imap';
    if (!_authAid && (!body.email || !body.app_password)) {
      msg.textContent = 'Please enter both Gmail address and App Password first.';
      return;
    }
    const r = await api(path, {method:'POST', body: JSON.stringify(body)});
    msg.textContent = r.ok ? `✓ IMAP connected (Inbox messages: ${r.mailbox_count ?? '?'})` : `✗ ${r.error || 'Test failed'}`;
  }catch(e){
    msg.textContent = '✗ ' + e.message;
  }
}

let _authSaving = false;

async function saveAuth(runLoginNow){
  if (_authSaving) return;
  const msg = $('authStatusMsg');
  const mode = $('authMode').value;
  const payload = {
    mode,
    email: $('authEmail').value.trim(),
    app_password: $('authAppPass').value.trim() || null,
    imap_host: $('authImapHost').value.trim() || 'imap.gmail.com',
    imap_port: Number($('authImapPort').value || 993),
    auto_relogin: $('authAutoRelogin').checked,
  };
  const btns = ['authSaveBtn', 'authSaveLoginBtn', 'authTestBtn', 'authRemoveBtn'].map(id => $(id)).filter(Boolean);
  _authSaving = true;
  btns.forEach(b => { b.disabled = true; });
  msg.textContent = runLoginNow ? 'Saving and launching headless browser auto-login…' : 'Saving…';
  try{
    if (!_authAid){
      payload.label = $('authLabel').value.trim();
      payload.login_now = !!runLoginNow;
      const r = await api('/admin/accounts/add-gmail', {method:'POST', body: JSON.stringify(payload)});
      toast(r.ok ? '✓ Account added and auto-logged in' : `Account added, but auto-login failed: ${r.error || ''}`, r.ok ? 'ok' : 'warn');
      $('authDialog').close();
      loadPool();
      return;
    }
    await api(`/admin/accounts/${_authAid}/auth`, {method:'PUT', body: JSON.stringify(payload)});
    if (runLoginNow && mode === 'gmail_imap'){
      const lr = await api(`/admin/accounts/${_authAid}/auto-login`, {method:'POST'});
      toast(lr.ok ? '✓ Auto-login succeeded' : `✗ Auto-login failed: ${lr.error || ''}`, lr.ok ? 'ok' : 'bad');
    } else {
      toast('✓ Auto-login config saved', 'ok');
    }
    $('authDialog').close();
    loadPool();
  }catch(e){
    msg.textContent = '✗ ' + e.message;
  }finally{
    _authSaving = false;
    btns.forEach(b => { b.disabled = false; });
  }
}

async function removeAuth(){
  if (!_authAid) return;
  try{
    await api(`/admin/accounts/${_authAid}/auth`, {method:'DELETE'});
    toast('Auto-login config removed', 'ok');
    $('authDialog').close();
    loadPool();
  }catch(e){ $('authStatusMsg').textContent = '✗ ' + e.message; }
}

async function triggerAutoLogin(aid, btn){
  if (_autoLoginBusy.has(aid)) return;
  _autoLoginBusy.add(aid);
  if (btn){ btn.disabled = true; btn.textContent = 'Logging in…'; }
  try{
    const r = await api(`/admin/accounts/${aid}/auto-login`, {method:'POST'});
    toast(r.ok ? '✓ Auto-login succeeded, cookies updated' : `✗ Auto-login failed: ${r.error || 'unknown error'}`, r.ok ? 'ok' : 'bad');
  }catch(e){
    toast('Auto-login failed: ' + e.message, 'bad');
  }finally{
    _autoLoginBusy.delete(aid);
    loadPool();
  }
}
