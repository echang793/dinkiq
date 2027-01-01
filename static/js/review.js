'use strict';
/* ---------------- quick review ----------------
   Play a rally, tap who won it, next. The ball often can't be tracked, and then nothing is scored; a person
   can call a rally in a second. Answers save in the background so the next clip starts at once. */
let rv = null;   // {sid, list: [rally indices], at, done, saving, failed, fix: timing panel open, busy: an edit is being saved}
let rvWant = null;   // a rally to open the timing panel on, from the "Fix…" menu
const RV_KINDS = { net: 'net', long: 'long', wide: 'wide' };
const RV_CALLS = { won: ['my_team', false], won_ue: ['my_team', true], lost: ['opp_team', false], lost_ue: ['opp_team', true], not_point: ['not_point', false] };

function unreviewedRallies(s) {
  const outs = (s && s.points && s.points.outcomes) || [];
  return outs.map((o, i) => o.winner === 'unknown' && !o.corrected ? i : -1).filter(i => i >= 0);
}
function goReview(id) { nav('#/s/' + encodeURIComponent(id || sid) + '/review'); }
function fixTiming(i) { rvWant = i; goReview(); }
function openReview() {
  const want = rvWant; rvWant = null;
  if (DEMO) { toast('Review needs the live backend'); return; }
  const rallies = (lastSession && lastSession.events && lastSession.events.rallies) || [];
  if (!rallies.length) { toast('No rallies to review in this video'); return; }
  const todo = unreviewedRallies(lastSession), all = rallies.map((_, i) => i), one = want != null && want < rallies.length;
  rv = { sid, list: todo.length && !one ? todo : all, at: one ? want : 0, done: 0, saving: Promise.resolve(), failed: 0, fix: one, busy: false };
  $('review').hidden = false;
  document.body.style.overflow = 'hidden';
  const v = $('rvVideo');
  v.src = BASE + '/api/session/' + sid + '/video';
  rvShow();
}
function rvRally() { return lastSession.events.rallies[rv.list[rv.at]]; }
function rvShow() {
  rvAsk(false);
  const i = rv.list[rv.at], r = rvRally(), o = lastSession.points.outcomes[i] || {};
  $('rvCount').textContent = (rv.at + 1) + ' of ' + rv.list.length;
  $('rvBar').style.width = Math.round(100 * rv.at / rv.list.length) + '%';
  $('rvInfo').textContent = 'Rally ' + (i + 1) + ' · ' + r.hits + ' hits · at ' + fmtClock(r.start);
  $('rvBack').disabled = rv.at === 0;
  const now = !o.corrected ? '' : o.not_point ? 'not_point' : isMyTeam(o.winner) ? (o.unforced_error ? 'won_ue' : 'won') : isOppTeam(o.winner) ? (o.unforced_error ? 'lost_ue' : 'lost') : '';
  document.querySelectorAll('#review [data-call]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.call === now)));
  document.querySelectorAll('#rvKind [data-kind]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.kind === o.error_kind)));
  rvFixUI();
  rvPlay();
}
function rvPlay() {
  const v = $('rvVideo'), mine = rv, r = rvRally(), from = Math.max(0, r.start - 1.5);
  let tries = 0;
  v.play().catch(() => {});      // inside the tap, so phones allow it
  (function go() {
    if (rv !== mine || rvRally() !== r) return;
    if (v.readyState >= 1) { v.currentTime = from; v.play().catch(() => {}); return; }
    if (++tries < 100) setTimeout(go, 100);
  })();
}
$('rvVideo').addEventListener('timeupdate', () => {
  if (!rv) return;
  const v = $('rvVideo'), r = rvRally();
  if (rv.fix) { rvScrubbed(); if (v.currentTime >= +$('rvScrub').max && !v.seeking) v.pause(); return; }
  if (v.currentTime > r.end + 2 && !v.seeking) v.pause();   // wait there: the ending is what decides it
});
// Your own error gets one more question, which is what the practice advice is built on.
function rvAsk(on) { $('rvKind').hidden = !on; $('rvWho').hidden = on; $('rvAskText').textContent = on ? 'Where did it go?' : 'Who won it?'; }
function rvCall(call, kind) {
  if (!rv || rv.busy) return;
  if (call === 'lost_ue' && kind === undefined) { rvAsk(true); return; }
  const i = rv.list[rv.at], mine = rv, [winner, unforced_error] = RV_CALLS[call];
  const o = lastSession.points.outcomes[i];
  o.corrected = true; o.not_point = call === 'not_point'; o.winner = o.not_point ? 'unknown' : winner; o.unforced_error = unforced_error;
  if (RV_KINDS[kind]) o.error_kind = kind; else delete o.error_kind;
  mine.done++;
  // one at a time and in order: each save rewrites the same file on the server
  mine.saving = mine.saving.then(() => api('/session/' + mine.sid + '/points/' + i, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ winner, unforced_error, ...(RV_KINDS[kind] ? { error_kind: kind } : {}) }) }))
    .catch(e => { mine.failed++; toast('Rally ' + (i + 1) + ' did not save: ' + e, true); });
  rvNext();
}
/* ---------- where the rally starts and ends ---------- */
const RV_AROUND = 6;       // seconds of video either side that the slider reaches
function rvWindow(r) { return r.window || [r.start, r.end]; }
function rvFixToggle() { if (!rv || rv.busy) return; rv.fix = !rv.fix; rvFixUI(); if (!rv.fix) rvPlay(); }
function rvFixUI() {
  $('rvFix').hidden = !rv.fix; $('rvAnswer').hidden = rv.fix;
  $('rvFixBtn').textContent = rv.fix ? 'Done fixing' : 'Fix timing';
  if (!rv.fix) return;
  const r = rvRally(), [a, b] = rvWindow(r), s = $('rvScrub'), dur = $('rvVideo').duration;
  s.min = Math.max(0, a - RV_AROUND).toFixed(2); s.max = Math.min(isFinite(dur) ? dur : 1e6, b + RV_AROUND).toFixed(2);
  const pct = t => Math.max(0, Math.min(100, 100 * (t - s.min) / (s.max - s.min)));
  $('rvSpan').style.left = pct(a) + '%'; $('rvSpan').style.width = pct(b) - pct(a) + '%';
  $('rvUndo').hidden = !r.window;
  $('rvJoin').disabled = rv.list[rv.at] + 1 >= lastSession.events.rallies.length;
  rvScrubbed();
}
function rvScrubbed() {
  const t = $('rvVideo').currentTime, [a] = rvWindow(rvRally());
  $('rvScrub').value = t;
  $('rvAt').textContent = fmtClock(t) + '.' + Math.floor(t % 1 * 10) + (t >= a ? ' · ' + (t - a).toFixed(1) + ' s in' : ' · before it starts');
}
function rvSeek(t) { const v = $('rvVideo'); v.pause(); v.currentTime = +t; rvScrubbed(); }
function rvTap() { const v = $('rvVideo'); if (rv && rv.fix && !v.paused) v.pause(); else if (rv && rv.fix) v.play().catch(() => {}); else rvPlay(); }
async function rvEdit(what) {
  if (!rv || rv.busy) return;
  const mine = rv, i = rv.list[rv.at], r = rvRally(), [a, b] = rvWindow(r), t = +$('rvVideo').currentTime.toFixed(2);
  const [method, path, body] = { start: ['PATCH', '', { start: t, end: b }], end: ['PATCH', '', { start: a, end: t }],
    split: ['POST', '/split', { at: t }], join: ['POST', '/join'], undo: ['DELETE', '/edit'] }[what];
  mine.busy = true;
  document.querySelectorAll('#rvFix button').forEach(x => { x.disabled = true; });
  try {
    await mine.saving;       // calls are saved by rally number, and this can change the numbers
    const s = await api('/session/' + mine.sid + '/rallies/' + i + path, { method, ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}) });
    if (sid !== mine.sid) return;
    const before = lastSession.events.rallies, now = s.events.rallies;
    lastSession = { ...lastSession, ...s };
    const moved = olds => now.map((n, k) => olds.some(o => rvWindow(o)[0] < rvWindow(n)[1] && rvWindow(n)[0] < rvWindow(o)[1]) ? k : -1).filter(k => k >= 0);
    mine.list = moved(mine.list.map(k => before[k]));
    const here = moved([r])[0];
    mine.at = Math.max(0, mine.list.indexOf(here)); mine.done++; mine.edited = true;
    toast({ start: 'New start saved', end: 'New end saved', split: 'Split into two rallies', join: 'Joined with the next rally', undo: 'Back to the detected timing' }[what]);
  } catch (e) { toast(String(e), true); }
  finally {
    mine.busy = false;
    document.querySelectorAll('#rvFix button').forEach(x => { x.disabled = false; });
    if (rv === mine) { if (mine.list.length) rvShow(); else closeReview(); }
  }
}
function rvNext() { if (rv.busy) return; if (rv.at + 1 >= rv.list.length) { closeReview(); return; } rv.at++; rvShow(); }
function rvPrev() { if (!rv.busy && rv.at > 0) { rv.at--; rvShow(); } }
async function closeReview(leaving) {
  if (!rv) return;
  const mine = rv; rv = null;
  $('review').hidden = true;
  document.body.style.overflow = '';
  const v = $('rvVideo'); v.pause(); v.removeAttribute('src'); try { v.load(); } catch (e) {}
  if (!leaving) history.replaceState(null, '', '#/s/' + encodeURIComponent(mine.sid));
  if (!mine.done) return;
  toast('Saving your calls…');
  await mine.saving;
  if (leaving || sid !== mine.sid) return;
  if (!mine.failed) toast(mine.edited ? 'Saved' : mine.done + (mine.done === 1 ? ' rally' : ' rallies') + ' scored');
  try { const s = await api('/session/' + mine.sid); if (sid === mine.sid) showResults(s); } catch (e) {}
}
document.addEventListener('keydown', e => {
  if (!rv || e.target.id === 'rvScrub') return;
  if (e.key === 'Escape') { closeReview(); return; }
  if (!$('rvKind').hidden) {
    const kind = { 1: 'net', 2: 'long', 3: 'wide', 0: null }[e.key];
    if (kind !== undefined) rvCall('lost_ue', kind);
    return;
  }
  const k = { 1: 'won', 2: 'won_ue', 3: 'lost', 4: 'lost_ue', 0: 'not_point' }[e.key];
  if (k && !rv.fix) rvCall(k); else if (e.key === 'ArrowRight') rvNext(); else if (e.key === 'ArrowLeft') rvPrev();
});
