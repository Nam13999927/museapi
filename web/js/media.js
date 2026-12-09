/* ================= Media Library ================= */
let _allMedia = [];
let _selectedMedia = new Set();
let _mediaKind = '';
let _mediaPage = 1;
let _mediaPageSize = 24;

function releaseMediaPlayer(){
  const video = $('mediaPlayer').querySelector('video');
  if (video){
    video.pause();
    video.removeAttribute('src');
    video.load();
  }
  $('mediaPlayer').replaceChildren();
}

function closeMediaPreview(){
  releaseMediaPlayer();
  if ($('mediaDialog').open) $('mediaDialog').close();
}

$('mediaDialog').addEventListener('close', releaseMediaPlayer);
$('mediaDialog').addEventListener('click', e => {
  if (e.target === $('mediaDialog')) closeMediaPreview();
});

function openMediaPreview(name){
  const media = _allMedia.find(m => m.name === name && m.kind === 'video');
  if (!media) return;
  releaseMediaPlayer();
  $('mediaPreviewTitle').textContent = name;
  const video = document.createElement('video');
  video.controls = true;
  video.playsInline = true;
  video.preload = 'none';
  // The original video URL is assigned only after an explicit click.
  video.src = media.url;
  $('mediaPlayer').appendChild(video);
  if (!$('mediaDialog').open) $('mediaDialog').showModal();
  video.play().catch(() => {}); // Controls remain available if autoplay is blocked.
}

$('mediaGrid').addEventListener('change', e => {
  const chk = e.target.closest('input[data-toggle-media]');
  if (!chk) return;
  const tile = chk.closest('.tile');
  if (tile && tile.dataset.name) toggleMediaSelect(tile.dataset.name);
});
$('mediaGrid').addEventListener('click', e => {
  const delBtn = e.target.closest('[data-del-media]');
  if (delBtn) {
    const tile = delBtn.closest('.tile');
    if (tile && tile.dataset.name) delSingleMedia(tile.dataset.name);
    return;
  }
  const trigger = e.target.closest('[data-play-video]');
  if (!trigger || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  openMediaPreview(trigger.closest('.tile').dataset.name);
});

function getFilteredMedia(){
  if (!_mediaKind) return _allMedia;
  return _allMedia.filter(m => m.kind === _mediaKind);
}

function updateMediaSelectionUI(){
  const count = _selectedMedia.size;
  const list = getFilteredMedia();
  const allSelected = list.length > 0 && list.every(m => _selectedMedia.has(m.name));
  const btnSelAll = $('btnSelectAllMedia');
  const btnDel = $('btnDelSelectedMedia');
  const countEl = $('selMediaCount');

  if (countEl) countEl.textContent = count;
  if (btnDel) {
    btnDel.style.display = count > 0 ? 'inline-flex' : 'none';
    const delTip = t(`Delete selected (${count})`);
    btnDel.title = delTip;
    btnDel.setAttribute('aria-label', delTip);
  }
  if (btnSelAll) {
    btnSelAll.classList.toggle('is-active', allSelected);
    const tip = t(allSelected ? 'Deselect all' : 'Select all');
    btnSelAll.title = tip;
    btnSelAll.setAttribute('aria-label', tip);
  }

  document.querySelectorAll('.tile[data-name]').forEach(el => {
    const name = el.getAttribute('data-name');
    const chk = el.querySelector('.tile-check');
    const isSel = _selectedMedia.has(name);
    if (chk) chk.checked = isSel;
    if (isSel) el.classList.add('selected');
    else el.classList.remove('selected');
  });
}

function toggleMediaSelect(name){
  if (_selectedMedia.has(name)) {
    _selectedMedia.delete(name);
  } else {
    _selectedMedia.add(name);
  }
  updateMediaSelectionUI();
}

function toggleSelectAllMedia(){
  const list = getFilteredMedia();
  if (!list.length) return;
  const allSelected = list.every(m => _selectedMedia.has(m.name));
  if (allSelected) {
    list.forEach(m => _selectedMedia.delete(m.name));
  } else {
    list.forEach(m => _selectedMedia.add(m.name));
  }
  updateMediaSelectionUI();
}

function setMediaKind(kind){
  _mediaKind = kind;
  _mediaPage = 1;
  document.querySelectorAll('.media-seg .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.mkind === kind);
  });
  renderMedia();
}

function goMediaPage(p){ _mediaPage = Math.max(1, p); renderMedia(); }
function onMediaPageSizeChange(){
  _mediaPageSize = Number($('mediaPageSize')?.value) || 24;
  _mediaPage = 1;
  renderMedia();
}

function renderMedia(){
  const list = getFilteredMedia();
  const total = list.length;
  const pages = Math.max(1, Math.ceil(total / _mediaPageSize));
  if (_mediaPage > pages) _mediaPage = pages;
  const start = (_mediaPage - 1) * _mediaPageSize;
  const slice = list.slice(start, start + _mediaPageSize);

  if ($('mediaPagerInfo')){
    $('mediaPagerInfo').textContent = _mediaKind
      ? `Showing ${total} of ${_allMedia.length} files`
      : `${total} files total`;
  }

  if ($('mediaPagerBtns')){
    const btns = [];
    btns.push(`<button type="button" class="pg-btn" ${_mediaPage <= 1 ? 'disabled' : ''} onclick="goMediaPage(${_mediaPage - 1})" aria-label="Previous page">‹</button>`);
    const winStart = Math.max(1, Math.min(_mediaPage - 2, pages - 4));
    const winEnd = Math.min(pages, winStart + 4);
    if (winStart > 1) btns.push(`<button type="button" class="pg-btn" onclick="goMediaPage(1)">1</button>${winStart > 2 ? '<span class="pg-dots">…</span>' : ''}`);
    for (let p = winStart; p <= winEnd; p++){
      btns.push(`<button type="button" class="pg-btn ${p === _mediaPage ? 'active' : ''}" onclick="goMediaPage(${p})">${p}</button>`);
    }
    if (winEnd < pages) btns.push(`${winEnd < pages - 1 ? '<span class="pg-dots">…</span>' : ''}<button type="button" class="pg-btn" onclick="goMediaPage(${pages})">${pages}</button>`);
    btns.push(`<button type="button" class="pg-btn" ${_mediaPage >= pages ? 'disabled' : ''} onclick="goMediaPage(${_mediaPage + 1})" aria-label="Next page">›</button>`);
    $('mediaPagerBtns').innerHTML = btns.join('');
  }

  if (!_allMedia.length){
    $('mediaGrid').innerHTML = '<div class="empty">No media files generated yet</div>';
    updateMediaSelectionUI();
    return;
  }
  if (!slice.length){
    $('mediaGrid').innerHTML = '<div class="empty">No media files in this category</div>';
    updateMediaSelectionUI();
    return;
  }

  $('mediaGrid').innerHTML = slice.map(m => {
    const isSel = _selectedMedia.has(m.name);
    const kindLabel = m.kind === 'video' ? 'Video' : 'Image';
    const openTip = m.kind === 'video' ? 'Play video' : 'Open';
    return `
    <div class="tile ${isSel ? 'selected' : ''}" data-name="${esc(m.name)}">
      <label class="check-tag" title="Select for batch actions" onclick="event.stopPropagation()">
        <input type="checkbox" class="tile-check" data-toggle-media ${isSel ? 'checked' : ''}>
      </label>
      <span class="tile-kind ${m.kind === 'video' ? 'is-vid' : 'is-img'}">${kindLabel}</span>
      ${m.kind === 'video'
        ? `<button type="button" class="thumb" data-play-video aria-label="Play video" title="Play video">
            ${m.thumbnail_url ? `<img src="${esc(m.thumbnail_url)}" loading="lazy" decoding="async" alt="" onerror="this.hidden=true">` : ''}
            <span class="play-icon" aria-hidden="true">▶</span>
          </button>`
        : `<div class="thumb"><img src="${esc(m.url)}" loading="lazy" alt=""></div>`}
      <div class="meta">
        <div class="nm" title="${esc(m.name)}">${esc(m.name)}</div>
        <div style="margin-top:3px">${fmtBytes(m.bytes)} · ${fmtTime(m.mtime)}</div>
        <div class="ac">
          <a class="tile-ic-btn info" href="${esc(m.url)}" target="_blank" ${m.kind === 'video' ? 'data-play-video' : ''} title="${openTip}" aria-label="${openTip}">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
          </a>
          <a class="tile-ic-btn" href="${esc(m.url)}" download title="Download" aria-label="Download">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          </a>
          <button type="button" class="tile-ic-btn danger" data-del-media title="Delete" aria-label="Delete">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
          </button>
        </div>
      </div>
    </div>`;
  }).join('');
  updateMediaSelectionUI();
}

async function delSingleMedia(name){
  if (!confirm(`Delete media file "${name}"? This cannot be undone.`)) return;
  try{
    const r = await api('/admin/media/delete', {
      method: 'POST',
      body: JSON.stringify({ names: [name] })
    });
    if (r.removed > 0) {
      toast('Deleted', 'ok');
      _selectedMedia.delete(name);
      loadMedia();
    } else {
      toast('File does not exist or was already deleted', 'warn');
      loadMedia();
    }
  }catch(e){
    toast('Delete failed: ' + e.message, 'bad');
  }
}

async function delSelectedMedia(){
  const count = _selectedMedia.size;
  if (!count) return toast('Select the media files to delete first', 'warn');
  if (!confirm(`Permanently delete the ${count} selected media file(s)? This cannot be undone.`)) return;

  const names = Array.from(_selectedMedia);
  const btn = $('btnDelSelectedMedia');
  if (btn) btn.disabled = true;

  try{
    const r = await api('/admin/media/delete', {
      method: 'POST',
      body: JSON.stringify({ names })
    });
    toast(`Deleted ${r.removed || 0} file(s)`, 'ok');
    _selectedMedia.clear();
    loadMedia();
  }catch(e){
    toast('Batch delete failed: ' + e.message, 'bad');
  }finally{
    if (btn) btn.disabled = false;
  }
}

async function loadMedia(){
  closeMediaPreview();
  try{
    const d = await api('/admin/media');
    const ms = d.media || [];
    _allMedia = ms;
    const validNames = new Set(ms.map(m => m.name));
    for (const name of Array.from(_selectedMedia)) {
      if (!validNames.has(name)) _selectedMedia.delete(name);
    }
    $('mediaCount').textContent = ms.length;
    $('sMedia').textContent = ms.length;
    renderMedia();
  }catch(e){ $('mediaGrid').innerHTML = `<div class="empty">Failed to load: ${esc(e.message)}</div>`; }
}
