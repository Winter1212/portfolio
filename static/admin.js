(function () {
  const A = window.ADMIN;
  const $ = s => document.querySelector(s);
  let state = { works: [], categories: [], settings: {} };

  // ---------- helpers ----------
  async function call(method, path, body) {
    const r = await fetch(A.api + path, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': A.csrf },
      body: body ? JSON.stringify(body) : undefined,
    });
    let j = {};
    try { j = await r.json(); } catch (e) {}
    if (r.status === 401) { location.reload(); }
    if (!r.ok) throw new Error(j.error || 'Something went wrong (' + r.status + ')');
    return j;
  }
  let toastT;
  function toast(msg, err) {
    const t = $('#toast');
    t.textContent = msg; t.className = 'toast' + (err ? ' err' : ''); t.hidden = false;
    clearTimeout(toastT); toastT = setTimeout(() => (t.hidden = true), err ? 5000 : 2200);
  }
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const catName = k => (state.categories.find(c => c[0] === k) || [0, k])[1];

  function putFile(target, blob, onProgress) {
    return new Promise((resolve, reject) => {
      const x = new XMLHttpRequest();
      x.open('PUT', target.url);
      for (const [k, v] of Object.entries(target.headers || {})) x.setRequestHeader(k, v);
      x.upload.onprogress = e => e.lengthComputable && onProgress && onProgress(e.loaded / e.total);
      x.onload = () => (x.status < 300 ? resolve() : reject(new Error('Upload to storage failed (' + x.status + '). Check the R2 CORS settings.')));
      x.onerror = () => reject(new Error('Upload blocked. Check the R2 bucket CORS settings (see README).'));
      x.send(blob);
    });
  }

  // ---------- thumbnails (made in the browser; the original is never touched) ----------
  function canvasToJpeg(src, w, h, max) {
    const k = Math.min(1, max / Math.max(w, h));
    const c = document.createElement('canvas');
    c.width = Math.round(w * k); c.height = Math.round(h * k);
    c.getContext('2d').drawImage(src, 0, 0, c.width, c.height);
    return new Promise(res => c.toBlob(res, 'image/jpeg', 0.84));
  }
  async function imageInfo(file) {
    try {
      const bmp = await createImageBitmap(file);
      const out = { width: bmp.width, height: bmp.height, thumb: await canvasToJpeg(bmp, bmp.width, bmp.height, 1400) };
      bmp.close && bmp.close();
      return out;
    } catch (e) { return {}; }   // e.g. unsupported format: the full image is used as its own preview
  }
  function videoInfo(file) {
    return new Promise(resolve => {
      const v = document.createElement('video');
      const url = URL.createObjectURL(file);
      const done = r => { URL.revokeObjectURL(url); resolve(r); };
      const t = setTimeout(() => done({}), 8000);
      v.muted = true; v.preload = 'metadata'; v.playsInline = true; v.src = url;
      v.onerror = () => { clearTimeout(t); done({}); };
      v.onloadedmetadata = () => { v.currentTime = Math.min(1, (v.duration || 1) / 4); };
      v.onseeked = async () => {
        clearTimeout(t);
        const w = v.videoWidth, h = v.videoHeight;
        done(w ? { width: w, height: h, thumb: await canvasToJpeg(v, w, h, 1400) } : {});
      };
    });
  }

  // ---------- upload queue ----------
  const queue = $('#queue');
  async function uploadOne(file) {
    const li = document.createElement('li');
    li.innerHTML = '<span></span><span class="st">Preparing…</span><div class="bar2"><i></i></div>';
    li.firstChild.textContent = file.name;
    queue.prepend(li);
    const st = li.querySelector('.st'), bar = li.querySelector('i');
    try {
      const isVideo = file.type.startsWith('video/') || /\.(mp4|mov|m4v|webm)$/i.test(file.name);
      const info = isVideo ? await videoInfo(file) : await imageInfo(file);
      const p = await call('POST', '/presign', { kind: 'work', filename: file.name, size: file.size, thumb: !!info.thumb });
      st.textContent = 'Uploading…';
      const total = file.size + (info.thumb ? info.thumb.size : 0);
      let doneBytes = 0;
      if (info.thumb && p.thumb_upload) {
        await putFile(p.thumb_upload, info.thumb);
        doneBytes = info.thumb.size;
      }
      await putFile(p.upload, file, f => {
        const pct = Math.round(((doneBytes + f * file.size) / total) * 100);
        bar.style.width = pct + '%'; st.textContent = pct + '%';
      });
      const title = file.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ');
      await call('POST', '/works', {
        key: p.key, thumb_key: info.thumb ? p.thumb_key : null, title,
        category: $('#up-cat').value, size: file.size, width: info.width, height: info.height,
      });
      bar.style.width = '100%'; st.textContent = 'Done ✓'; st.className = 'st ok';
      setTimeout(() => li.remove(), 4000);
    } catch (e) {
      st.textContent = e.message; st.className = 'st e';
    }
  }
  async function uploadFiles(list) {
    const files = [...list];
    const q = files.slice();
    // 2 at a time keeps big videos from starving each other
    await Promise.all([0, 1].map(async () => { while (q.length) await uploadOne(q.shift()); }));
    await refresh();
    toast('Upload finished');
  }
  $('#files').onchange = e => { uploadFiles(e.target.files); e.target.value = ''; };
  const drop = $('#drop');
  ['dragenter', 'dragover'].forEach(n => drop.addEventListener(n, e => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(n => drop.addEventListener(n, e => { e.preventDefault(); drop.classList.remove('over'); }));
  drop.addEventListener('drop', e => e.dataTransfer.files.length && uploadFiles(e.dataTransfer.files));

  $('#embed-add').onclick = async () => {
    const url = $('#embed-url').value.trim();
    if (!url) return;
    try {
      await call('POST', '/works', { type: 'embed', embed_url: url, title: 'Video', category: $('#up-cat').value });
      $('#embed-url').value = ''; toast('Link added — click Edit to give it a title'); refresh();
    } catch (e) { toast(e.message, true); }
  };

  // ---------- works list ----------
  function render() {
    const f = $('#filter').value;
    const items = state.works.filter(w => f === 'all' || w.category === f);
    $('#count').textContent = '(' + state.works.length + ')';
    const list = $('#list');
    list.innerHTML = items.length ? '' : '<p class="mute">Nothing here yet — add your first work above.</p>';
    items.forEach(w => {
      const d = document.createElement('div');
      d.className = 'item'; d.draggable = true; d.dataset.id = w.id;
      d.innerHTML =
        '<div class="im">' + (w.thumb_url ? '<img loading="lazy" src="' + esc(w.thumb_url) + '" alt="">' : '') +
        '<span class="tag">' + esc(w.type) + '</span></div>' +
        '<div class="meta"><b>' + esc(w.title) + '</b><span>' + esc(catName(w.category)) + '</span></div>' +
        '<div class="act"><button class="btn" data-a="edit">Edit</button>' +
        '<a class="btn" target="_blank" rel="noopener" href="' + esc(w.full_url) + '">Open</a>' +
        '<button class="btn danger" data-a="del">Delete</button></div>';
      list.appendChild(d);
    });
  }
  $('#list').addEventListener('click', async e => {
    const b = e.target.closest('button[data-a]'); if (!b) return;
    const id = b.closest('.item').dataset.id, w = state.works.find(x => x.id === id);
    if (b.dataset.a === 'edit') openEdit(w);
    if (b.dataset.a === 'del' && confirm('Delete "' + w.title + '" and its files from R2? This cannot be undone.')) {
      try { await call('DELETE', '/works/' + id); toast('Deleted'); refresh(); } catch (er) { toast(er.message, true); }
    }
  });

  // drag to reorder (only when showing "All")
  let dragEl = null;
  const list = $('#list');
  list.addEventListener('dragstart', e => { dragEl = e.target.closest('.item'); dragEl && dragEl.classList.add('drag'); });
  list.addEventListener('dragover', e => {
    if (!dragEl) return; e.preventDefault();
    const over = e.target.closest('.item');
    if (over && over !== dragEl) {
      const r = over.getBoundingClientRect();
      const after = (e.clientX - r.left) / r.width > 0.5;
      list.insertBefore(dragEl, after ? over.nextSibling : over);
    }
  });
  list.addEventListener('dragend', async () => {
    if (!dragEl) return;
    dragEl.classList.remove('drag'); dragEl = null;
    if ($('#filter').value !== 'all') { toast('Switch the filter to "All" to reorder', true); return render(); }
    const ids = [...list.querySelectorAll('.item')].map(i => i.dataset.id);
    try { await call('POST', '/reorder', { ids }); state.works.sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id)); toast('Order saved'); }
    catch (e) { toast(e.message, true); }
  });

  // edit dialog
  const dlg = $('#edit'), ef = $('#edit-form');
  let editing = null;
  function openEdit(w) {
    editing = w;
    ef.elements.title.value = w.title; ef.elements.description.value = w.description || ''; ef.elements.category.value = w.category;
    dlg.showModal();
  }
  ef.addEventListener('submit', async e => {
    if (e.submitter && e.submitter.value !== 'save') return;
    try {
      await call('PUT', '/works/' + editing.id, { title: ef.elements.title.value, category: ef.elements.category.value, description: ef.elements.description.value });
      toast('Saved'); refresh();
    } catch (er) { toast(er.message, true); }
  });

  // ---------- software & tools (with logos) ----------
  let tools = [];
  function renderTools() {
    const box = $('#tools-list'); box.innerHTML = '';
    tools.forEach((t, i) => {
      const row = document.createElement('div'); row.className = 'toolrow';
      const lg = document.createElement('label'); lg.className = 'logo'; lg.title = 'Upload logo';
      lg.innerHTML = t.logo_url ? '<img alt="" src="' + esc(t.logo_url) + '">' : '+';
      const f = document.createElement('input'); f.type = 'file'; f.hidden = true;
      f.accept = 'image/png,image/jpeg,image/webp,image/svg+xml,.svg';
      f.onchange = async () => {
        const file = f.files[0]; if (!file) return;
        try {
          toast('Uploading logo…');
          const p = await call('POST', '/presign', { kind: 'toollogo', filename: file.name, size: file.size });
          await putFile(p.upload, file);
          t.logo_key = p.key; t.logo_url = URL.createObjectURL(file); renderTools(); toast('Logo ready - press Save changes');
        } catch (e) { toast(e.message, true); }
      };
      lg.appendChild(f);
      const n = document.createElement('input'); n.type = 'text'; n.maxLength = 60; n.value = t.name; n.placeholder = 'e.g. Adobe Photoshop';
      n.oninput = () => (t.name = n.value);
      const x = document.createElement('button'); x.type = 'button'; x.className = 'btn x'; x.textContent = '✕'; x.title = 'Remove';
      x.onclick = () => { tools.splice(i, 1); renderTools(); };
      row.append(lg, n, x); box.appendChild(row);
    });
  }
  $('#tool-add').onclick = () => { tools.push({ name: '', logo_key: '', logo_url: null }); renderTools(); box_focus(); };
  function box_focus() { const r = document.querySelectorAll('#tools-list input[type=text]'); r.length && r[r.length - 1].focus(); }

  // ---------- settings ----------
  const sf = $('#settings');
  const FIELDS = ['name', 'tagline', 'about', 'email', 'phone', 'education', 'experience', 'languages', 'interests', 'location', 'accent', 'instagram', 'behance', 'youtube', 'facebook', 'linkedin', 'tiktok', 'website'];
  function fillSettings() {
    FIELDS.forEach(k => (sf.elements[k].value = state.settings[k] || ''));
    tools = (state.settings.tools || []).map(t => ({ name: t.name, logo_key: t.logo_key || '', logo_url: t.logo_url || null })); renderTools();
    $('#portrait-img').src = state.settings.portrait_url || 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==';
  }
  sf.addEventListener('submit', async e => {
    e.preventDefault();
    const body = {}; FIELDS.forEach(k => (body[k] = sf.elements[k].value));
    body.tools = tools.filter(t => t.name.trim()).map(t => ({ name: t.name.trim(), logo_key: t.logo_key || '' }));
    try { const r = await call('PUT', '/settings', body); state.settings = r.settings; fillSettings(); toast('Profile saved'); }
    catch (er) { toast(er.message, true); }
  });
  $('#portrait').onchange = async e => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    try {
      toast('Uploading portrait…');
      const p = await call('POST', '/presign', { kind: 'portrait', filename: f.name, size: f.size });
      await putFile(p.upload, f);
      const r = await call('PUT', '/settings', { portrait_key: p.key });
      state.settings = r.settings; fillSettings(); toast('Portrait updated');
    } catch (er) { toast(er.message, true); }
  };
  $('#portrait-rm').onclick = async () => {
    try { const r = await call('PUT', '/settings', { portrait_key: '' }); state.settings = r.settings; fillSettings(); } catch (er) { toast(er.message, true); }
  };

  // ---------- tabs & boot ----------
  document.querySelectorAll('.tab').forEach(t => t.onclick = () => {
    document.querySelectorAll('.tab').forEach(x => x.classList.toggle('active', x === t));
    $('#tab-works').hidden = t.dataset.tab !== 'works';
    $('#tab-settings').hidden = t.dataset.tab !== 'settings';
  });
  $('#filter').onchange = render;

  async function refresh() {
    state = await call('GET', '/state');
    const opts = state.categories.map(c => '<option value="' + c[0] + '">' + esc(c[1]) + '</option>').join('');
    const keep = [$('#up-cat').value, $('#filter').value];
    $('#up-cat').innerHTML = opts; $('#edit-cat').innerHTML = opts;
    $('#filter').innerHTML = '<option value="all">All categories</option>' + opts;
    if (keep[0]) $('#up-cat').value = keep[0];
    if (keep[1]) $('#filter').value = keep[1];
    const m = $('#mode');
    m.textContent = state.mode === 'r2' ? 'Storage: Cloudflare R2' : 'Local test mode (R2 not connected)';
    m.className = 'badge' + (state.mode === 'r2' ? '' : ' warn');
    fillSettings(); render();
  }
  refresh().catch(e => toast(e.message, true));
})();
