'use strict';
/* ---------------- quick review ----------------
   Play a rally, tap who won it, next. The ball often can't be tracked, and then nothing is scored; a person
   can call a rally in a second. Answers save in the background so the next clip starts at once. */
let rv = null;   // {sid, list: [rally indices], at, done, saving, failed}
const RV_CALLS = { won: ['my_team', false], won_ue: ['my_team', true], lost: ['opp_team', false], lost_ue: ['opp_team', true], not_point: ['not_point', false] };

function unreviewedRallies(s) {
  const outs = (s && s.points && s.points.outcomes) || [];
  return outs.map((o, i) => o.winner === 'unknown' && !o.corrected ? i : -1).filter(i => i >= 0);
}
function goReview(id) { nav('#/s/' + encodeURIComponent(id || sid) + '/review'); }
function openReview() {
  if (DEMO) { toast('Review needs the live backend'); return; }
  const rallies = (lastSession && lastSession.events && lastSession.events.rallies) || [];
  if (!rallies.length) { toast('No rallies to review in this video'); return; }
  const todo = unreviewedRallies(lastSession);
  rv = { sid, list: todo.length ? todo : rallies.map((_, i) => i), at: 0, done: 0, saving: Promise.resolve(), failed: 0 };
  $('review').hidden = false;
  document.body.style.overflow = 'hidden';
  const v = $('rvVideo');
  v.src = BASE + '/api/session/' + sid + '/video';
  rvShow();
}
function rvRally() { return lastSession.events.rallies[rv.list[rv.at]]; }
function rvShow() {
  const i = rv.list[rv.at], r = rvRally(), o = lastSession.points.outcomes[i] || {};
  $('rvCount').textContent = (rv.at + 1) + ' of ' + rv.list.length;
  $('rvBar').style.width = Math.round(100 * rv.at / rv.list.length) + '%';
  $('rvInfo').textContent = 'Rally ' + (i + 1) + ' · ' + r.hits + ' hits · at ' + fmtClock(r.start);
  $('rvBack').disabled = rv.at === 0;
  const now = !o.corrected ? '' : o.not_point ? 'not_point' : isMyTeam(o.winner) ? (o.unforced_error ? 'won_ue' : 'won') : isOppTeam(o.winner) ? (o.unforced_error ? 'lost_ue' : 'lost') : '';
  document.querySelectorAll('#review [data-call]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.call === now)));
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
  if (v.currentTime > r.end + 2 && !v.seeking) v.pause();   // wait there: the ending is what decides it
});
function rvCall(call) {
  if (!rv) return;
  const i = rv.list[rv.at], mine = rv, [winner, unforced_error] = RV_CALLS[call];
  const o = lastSession.points.outcomes[i];
  o.corrected = true; o.not_point = call === 'not_point'; o.winner = o.not_point ? 'unknown' : winner; o.unforced_error = unforced_error;
  mine.done++;
  // one at a time and in order: each save rewrites the same file on the server
  mine.saving = mine.saving.then(() => api('/session/' + mine.sid + '/points/' + i, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ winner, unforced_error }) }))
    .catch(e => { mine.failed++; toast('Rally ' + (i + 1) + ' did not save: ' + e, true); });
  rvNext();
}
function rvNext() { if (rv.at + 1 >= rv.list.length) { closeReview(); return; } rv.at++; rvShow(); }
function rvPrev() { if (rv.at > 0) { rv.at--; rvShow(); } }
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
  if (!mine.failed) toast(mine.done + (mine.done === 1 ? ' rally' : ' rallies') + ' scored');
  try { const s = await api('/session/' + mine.sid); if (sid === mine.sid) showResults(s); } catch (e) {}
}
document.addEventListener('keydown', e => {
  if (!rv) return;
  const k = { 1: 'won', 2: 'won_ue', 3: 'lost', 4: 'lost_ue', 0: 'not_point' }[e.key];
  if (k) rvCall(k); else if (e.key === 'Escape') closeReview(); else if (e.key === 'ArrowRight') rvNext(); else if (e.key === 'ArrowLeft') rvPrev();
});
