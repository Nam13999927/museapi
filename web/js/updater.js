/* ================= Queue Settings & Status Refresh (Pure Local Mode) ================= */
let generationQueueLoaded = false;
function renderGenerationQueue(settings, config) {
  if (!settings) return;
  if (!generationQueueLoaded) { $('generationQueueTimeout').value = settings.queue_timeout; generationQueueLoaded = true; }
  $('generationQueueSummary').textContent = `Execution budget: video ${config.video_timeout}s · image ${config.image_timeout}s`;
}
async function saveGenerationQueue() {
  if (!$('generationQueueForm').reportValidity()) return;
  const button=$('generationQueueSave');button.disabled=true;
  try { await api('/admin/generation-queue',{method:'PUT',body:JSON.stringify({queue_timeout:Number($('generationQueueTimeout').value)})}); generationQueueLoaded=false;await loadStatus();toast('Queue settings saved','ok'); }
  catch(e){toast(e.message,'bad');}finally{button.disabled=false;}
}
function taskDuration(task) {
  if (task.total_elapsed == null && task.queue_elapsed == null) return task.elapsed ? `${task.elapsed}s` : '—';
  const total = task.total_elapsed ?? Math.max(0, Date.now()/1000 - task.created_at);
  const queue = task.status === 'queued' ? total : task.queue_elapsed || 0;
  const generation = task.elapsed ?? (task.status === 'processing' ? Math.max(0, total - queue) : 0);
  return `Queue ${queue.toFixed(1)}s<br>Generate ${generation.toFixed(1)}s<br>Total ${total.toFixed(1)}s`;
}


/* ================= Status Refresh ================= */
async function loadStatus(){
  try{
    const d = await api('/admin/status');
    renderGenerationQueue(d.generation_queue, d.config);
    $('pSvc').className = 'pill on';
    $('pSvc').innerHTML = '<span class="led"></span>Service <b>OK</b>';
    $('pBr').className = 'pill ' + (d.browser_running ? 'on' : 'off');
    $('pBr').innerHTML = `<span class="led"></span>Browser <b>${d.browser_running ? 'Running' : 'Idle'}</b>`;
    $('sMedia').textContent = d.media_count ?? 0;
    if (d.base_url){ $('dBase').textContent = d.base_url; $('inBase').value = d.base_url; }
  }catch(e){
    if (authOK === false){
      $('pSvc').className = 'pill';
      $('pSvc').innerHTML = '<span class="led"></span>Service <b>Login required</b>';
    } else {
      $('pSvc').className = 'pill off';
      $('pSvc').innerHTML = '<span class="led"></span>Service <b>' + esc(e.message).slice(0,28) + '</b>';
    }
  }
}

function refreshAll(){ loadStatus(); loadPool(); loadApikey(); checkUpdates(false); }

const UPDATE_DISMISS_PREFIX = 'muse2api_dismiss_update_';
let _lastRemoteVer = '';

function dismissUpdateBanner(){
  if ($('updateBanner')) $('updateBanner').style.display = 'none';
  if (_lastRemoteVer) {
    try { localStorage.setItem(UPDATE_DISMISS_PREFIX + _lastRemoteVer, '1'); } catch(_) {}
  }
}

async function checkUpdates(force = false){
  if (!KEY) return;
  const btn = $('verCheckBtn');
  if (btn) btn.disabled = true;
  try{
    const d = await api(force ? '/admin/update/check?force=1' : '/admin/update/check');
    if (!d) return;
    const localVer = d.local_version || '—';
    if ($('appVersion')) $('appVersion').textContent = 'v' + localVer;
    if ($('verCurrent')) $('verCurrent').textContent = 'v' + localVer;
    if ($('verRepoLink') && (d.release_url || d.repo_url)) {
      $('verRepoLink').href = d.release_url || d.repo_url;
      $('verRepoLink').style.display = '';
    }
    if (d.local_only) {
      if ($('verStatus')) $('verStatus').textContent = t('Local mode (update check disabled)');
      return;
    }
    if (d.check_error) {
      if ($('verStatus')) $('verStatus').textContent = t('Could not check GitHub (offline or rate-limited)');
      if (force) toast(t('Could not check GitHub: ') + d.check_error, 'warn');
      return;
    }
    if (d.has_update && d.remote_version) {
      _lastRemoteVer = d.remote_version;
      if ($('verStatus')) $('verStatus').textContent = t(`New version v${d.remote_version} available`);
      const hi = LANG === 'vi'
        ? (d.remote_highlights_vi && d.remote_highlights_vi.length ? d.remote_highlights_vi : d.remote_highlights_en)
        : (d.remote_highlights_en && d.remote_highlights_en.length ? d.remote_highlights_en : d.remote_highlights_vi);
      const hiText = (hi || []).slice(0, 3).map(x => '• ' + x).join('  ');
      if ($('verHighlights')) $('verHighlights').textContent = hiText;
      let dismissed = false;
      try { dismissed = localStorage.getItem(UPDATE_DISMISS_PREFIX + d.remote_version) === '1'; } catch(_) {}
      if (!dismissed || force) {
        if ($('updateBannerTitle')) {
          $('updateBannerTitle').innerHTML = `<b>${esc(t(`New MuseAPI v${d.remote_version} available`))}</b> <span class="tag">${esc(t(`Current: v${localVer}`))}</span>`;
        }
        if ($('updateBannerNotes')) $('updateBannerNotes').textContent = hiText;
        if ($('updateBannerLink')) $('updateBannerLink').href = d.release_url || d.repo_url || '#';
        if ($('updateBanner')) $('updateBanner').style.display = '';
      }
    } else {
      if ($('verStatus')) $('verStatus').textContent = t('Up to date');
      if ($('updateBanner')) $('updateBanner').style.display = 'none';
      if (force) toast(t('You are already on the latest version'), 'ok');
    }
  }catch(_){
    if ($('verStatus')) $('verStatus').textContent = t('Could not check GitHub');
  }finally{
    if (btn) btn.disabled = false;
  }
}

refreshAll();
setInterval(() => {
  if (document.hidden || authOK === false) return;
  loadStatus(); loadPool(true);
  if ($('tab-tasks').classList.contains('active')) loadTasks();
}, 8000);
