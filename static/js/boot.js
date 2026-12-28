'use strict';
/* ---------------- launch splash ----------------
   Up from the first paint (inline in dashboard.html) until the first screen has its data. Opened from the
   home screen it stays at least 900 ms, so a fast load is a short animation and not a flicker. A failed or
   hung load must never leave it covering the page: failure reveals too, and `cap` bounds the wait. */
function splashUntil(ready, cap) {
  const el = $('splash');
  if (!el) return;
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const installed = matchMedia('(display-mode: standalone)').matches || navigator.standalone;
  const hold = installed ? wait(Math.max(0, 900 - performance.now())) : null;
  const hide = () => { el.classList.add('out'); setTimeout(() => el.remove(), 400); };
  Promise.race([Promise.all([ready, hold]), wait(cap)]).then(hide, hide);
}

/* ---------------- boot sequence (first visit) ---------------- */
function endBoot() {
  const b = $('boot');
  if (!b || !b.isConnected || b._out) return;
  b._out = 1;
  localStorage.setItem('pc_booted', '1');
  b.classList.add('out');
  setTimeout(() => b.remove(), 520);
}
(function bootSeq() {
  const b = $('boot');
  if (!b) return;
  if (localStorage.getItem('pc_booted') || noMotion()) { b.remove(); return; }
  if ($('splash')) $('splash').remove();   // the first-visit sequence takes over; never both
  b.classList.add('go');
  setTimeout(endBoot, 2600);
})();

/* ---------------- boot ---------------- */
function attachTilt(el) {
  if (!el || el._tilt) return; el._tilt = true;
  el.classList.add('tilt');
  el.addEventListener('pointerenter', () => { if (!noMotion()) el.style.animation = 'none'; });
  el.addEventListener('pointermove', e => {
    if (noMotion()) return;
    const r = el.getBoundingClientRect();
    const rx = ((e.clientY - r.top) / r.height - .5) * -7, ry = ((e.clientX - r.left) / r.width - .5) * 7;
    el.style.transform = 'perspective(700px) rotateX(' + rx.toFixed(2) + 'deg) rotateY(' + ry.toFixed(2) + 'deg)';
  });
  el.addEventListener('pointerleave', () => { el.style.transform = ''; });
}
// the ticker is filled by loadHome() on the Home route; only build it here when booting onto another page
if (location.hash && location.hash !== '#/' && matchMedia('(min-width:701px)').matches) buildRibbon();
attachTilt(document.querySelector('.figcard'));
applySkin(localStorage.getItem('pc_skin') || 'night');
splashUntil(route(), 6000);
booted = true;

// installable + an honest offline page. Relative URL so it also works under a path prefix.
if ('serviceWorker' in navigator && !DEMO) {
  addEventListener('load', () => navigator.serviceWorker.register('sw.js').catch(() => {}));
}
