(function () {
  const works = JSON.parse(document.getElementById('works-data').textContent);
  const cards = [...document.querySelectorAll('.card')];
  const lb = document.getElementById('lb');
  const stage = document.getElementById('stage');
  let visible = [];   // indexes of the works in the section being viewed
  let pos = 0;

  function show(p) {
    pos = (p + visible.length) % visible.length;
    const w = works[visible[pos]];
    stage.innerHTML = '';
    let el;
    if (w.type === 'image') {
      el = new Image();
      if (w.thumb_url && w.thumb_url !== w.full_url) el.src = w.thumb_url; // instant preview…
      const full = new Image();
      full.onload = () => { el.src = w.full_url; };                        // …then full size
      full.src = w.full_url;
      el.alt = w.title;
    } else if (w.type === 'video') {
      el = document.createElement('video');
      el.src = w.full_url; el.controls = true; el.autoplay = true; el.playsInline = true;
      if (w.thumb_url) el.poster = w.thumb_url;
    } else {
      el = document.createElement('iframe');
      el.src = w.full_url; el.allowFullscreen = true;
      el.allow = 'autoplay; fullscreen; picture-in-picture';
      el.referrerPolicy = 'strict-origin-when-cross-origin';
    }
    stage.appendChild(el);
    document.getElementById('lbt').textContent = w.title;
    document.getElementById('lbc').textContent = window.CAT_NAMES[w.category] || '';
    document.getElementById('lbd').textContent = w.description || '';
    const o = document.getElementById('lbo');
    o.hidden = w.type === 'embed';
    o.href = w.full_url;
    const many = visible.length > 1;
    lb.querySelector('.prev').hidden = lb.querySelector('.next').hidden = !many;
  }
  function open(i) {
    const cat = works[i].category;
    visible = cards.filter(c => c.dataset.cat === cat).map(c => +c.dataset.i);
    const p = visible.indexOf(i);
    if (p < 0) return;
    lb.hidden = false;
    document.body.style.overflow = 'hidden';
    show(p);
  }
  function close() {
    lb.hidden = true; stage.innerHTML = '';
    document.body.style.overflow = '';
  }

  cards.forEach(c => {
    c.addEventListener('click', () => open(+c.dataset.i));
    c.addEventListener('keydown', e => { if (e.key === 'Enter') open(+c.dataset.i); });
  });
  lb.querySelector('.lb-x').onclick = close;
  lb.querySelector('.prev').onclick = () => show(pos - 1);
  lb.querySelector('.next').onclick = () => show(pos + 1);
  lb.addEventListener('click', e => { if (e.target === lb || e.target === stage) close(); });
  document.addEventListener('keydown', e => {
    if (lb.hidden) return;
    if (e.key === 'Escape') close();
    if (e.key === 'ArrowLeft') show(pos - 1);
    if (e.key === 'ArrowRight') show(pos + 1);
  });
  let sx = 0;
  lb.addEventListener('touchstart', e => { sx = e.touches[0].clientX; }, { passive: true });
  lb.addEventListener('touchend', e => {
    const d = e.changedTouches[0].clientX - sx;
    if (Math.abs(d) > 60) show(pos + (d < 0 ? 1 : -1));
  });

  // scroll-in animation (content stays visible if JS or IntersectionObserver is missing)
  const rev = document.querySelectorAll('.reveal');
  if ('IntersectionObserver' in window) {
    document.documentElement.classList.add('js');
    const io = new IntersectionObserver(es => es.forEach(e => {
      if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); }
    }), { rootMargin: '0px 0px -6% 0px', threshold: 0.05 });
    rev.forEach(el => io.observe(el));
  }
})();
