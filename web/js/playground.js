/* ================= API Playground ================= */
async function runImage(){
  const btn = $('imgBtn'), box = $('imgRes');
  const prompt = $('imgPrompt').value.trim();
  if (!prompt) return toast('Please enter a prompt', 'warn');
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span>Generating…';
  box.className = 'result show';
  box.innerHTML = '<span class="spin"></span>Submitting image task; status will be polled during generation…';
  const t0 = Date.now();
  try{
    let r = await api('/v1/images/tasks', {method:'POST',
      body: JSON.stringify({prompt, size: $('imgSize').value, timeout:600})});
    const taskId = r.id;
    const deadline = Date.now() + 15 * 60 * 1000;
    let failures = 0;
    while (r.status !== 'completed') {
      if (Date.now() >= deadline) throw new Error('Waited more than 15 minutes; check the result in Tasks and do not resubmit');
      if (r.status === 'failed') throw new Error(r.error || 'Image generation failed');
      box.textContent = `Task ${taskId} · ${r.status} · waited ${Math.floor((Date.now()-t0)/1000)}s`;
      await new Promise(resolve => setTimeout(resolve, 3000));
      try {
        r = await api('/v1/images/tasks/' + encodeURIComponent(taskId));
        failures = 0;
      } catch (e) {
        if (++failures >= 6) throw new Error('Status polling is temporarily failing; check Tasks and do not resubmit');
      }
    }
    const it = r.data[0];
    box.innerHTML = `<b style="color:var(--ok)">✓ Generated successfully</b>
      <span class="mono" style="color:var(--muted);margin-left:10px">${((Date.now()-t0)/1000).toFixed(1)}s · ${fmtBytes(it.bytes)}</span>
      <img src="${esc(it.url)}" alt="">
      <pre class="out">${esc(JSON.stringify(r, null, 2))}</pre>`;
    loadMedia();
  }catch(e){
    box.innerHTML = `<b style="color:var(--bad)">✗ Generation failed</b><pre class="out">${esc(e.message)}</pre>`;
  }finally{ btn.disabled = false; btn.textContent = 'Generate image'; }
}

async function runVideo(){
  const btn = $('vidBtn'), box = $('vidRes');
  const prompt = $('vidPrompt').value.trim();
  if (!prompt) return toast('Please enter a prompt', 'warn');
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span>Generating…';
  box.className = 'result show';
  box.innerHTML = '<span class="spin"></span>Creating video task…';
  const t0 = Date.now();
  try{
    let s = await api('/v1/videos', {method:'POST', body: JSON.stringify({
      prompt, duration: parseInt($('vidDur').value) || 5, size: $('vidSize').value})});
    const taskId = s.id;
    const deadline = Date.now() + 15 * 60 * 1000;
    let failures = 0;
    while (s.status !== 'succeeded' && s.status !== 'completed') {
      if (Date.now() >= deadline) throw new Error('Waited more than 15 minutes; check the result in Tasks and do not resubmit');
      if (s.status === 'failed') throw new Error(s.error || 'Video generation failed');
      const el = ((Date.now()-t0)/1000).toFixed(0);
      box.innerHTML = `<span class="spin"></span>Task ${esc(s.status)} · waited ${el}s (videos usually take 60–120 seconds)…`;
      await new Promise(resolve => setTimeout(resolve, 4000));
      try {
        s = await api('/v1/videos/' + encodeURIComponent(taskId));
        failures = 0;
      } catch (e) {
        if (++failures >= 6) throw new Error('Status polling is temporarily failing; check Tasks and do not resubmit');
      }
    }
    const el = ((Date.now()-t0)/1000).toFixed(0);
    const vurl = (s.result && s.result.url) || s.url || '';
    const vbytes = (s.result && s.result.bytes) || 0;
    box.innerHTML = `<b style="color:var(--ok)">✓ Generated successfully</b>
      <span class="mono" style="color:var(--muted);margin-left:10px">${el}s · ${fmtBytes(vbytes)}</span>
      <video src="${esc(vurl)}" controls playsinline></video>
      <pre class="out">${esc(JSON.stringify(s, null, 2))}</pre>`;
    loadMedia(); loadTasks();
  }catch(e){
    box.innerHTML = `<b style="color:var(--bad)">✗ Generation failed</b><pre class="out">${esc(e.message)}</pre>`;
  }finally{
    btn.disabled = false;
    btn.textContent = 'Generate video';
  }
}
