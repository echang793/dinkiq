'use strict';
/* Court geometry for the calibration screen. Mirrors src/court.py: x across 0..20 ft, y along 0..44 ft,
   net at 22, kitchen lines at 15 and 29. The server fits the real homography from the taps; this fits
   the same thing in the browser so the user can SEE the fitted court (and which tap is off) before
   spending minutes on an analysis. Pure functions, no DOM: unit-tested under node. */

const COURT_W = 20, COURT_L = 44;
const CAL_CORNER_TARGETS = [[0, 0], [COURT_W, 0], [COURT_W, COURT_L], [0, COURT_L]];   // far-L, far-R, near-R, near-L
const CAL_KITCHEN_TARGETS = [[0, 15], [COURT_W, 15], [COURT_W, 29], [0, 29]];
// every line of the court, as court-space segments
const COURT_LINES = [
  [[0, 0], [COURT_W, 0]], [[COURT_W, 0], [COURT_W, COURT_L]], [[COURT_W, COURT_L], [0, COURT_L]], [[0, COURT_L], [0, 0]],
  [[0, 15], [COURT_W, 15]], [[0, 29], [COURT_W, 29]],            // kitchen lines
  [[0, 22], [COURT_W, 22]],                                      // net
  [[10, 0], [10, 15]], [[10, 29], [10, COURT_L]],                // centre lines
];

// Gaussian elimination with partial pivoting; null when (near-)singular
function solveLinear(A, b) {
  const n = b.length, M = A.map((row, i) => row.concat([b[i]]));
  for (let c = 0; c < n; c++) {
    let p = c;
    for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[p][c])) p = r;
    if (Math.abs(M[p][c]) < 1e-10) return null;
    [M[c], M[p]] = [M[p], M[c]];
    for (let r = c + 1; r < n; r++) {
      const f = M[r][c] / M[c][c];
      for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k];
    }
  }
  const x = new Array(n).fill(0);
  for (let r = n - 1; r >= 0; r--) {
    let s = M[r][n];
    for (let k = r + 1; k < n; k++) s -= M[r][k] * x[k];
    x[r] = s / M[r][r];
  }
  return x;
}

// pairs: [[courtX, courtY], [px, py]] (>= 4). Least-squares court->image homography, h33 = 1
// (8 numbers). `scale` is the image width, only used to keep the numbers well conditioned.
function fitHomography(pairs, scale) {
  if (!pairs || pairs.length < 4) return null;
  const A = [], b = [];
  for (const [[cx, cy], [px, py]] of pairs) {
    const X = cx / COURT_L, Y = cy / COURT_L, u = px / scale, v = py / scale;
    A.push([X, Y, 1, 0, 0, 0, -u * X, -u * Y]); b.push(u);
    A.push([0, 0, 0, X, Y, 1, -v * X, -v * Y]); b.push(v);
  }
  const AtA = Array.from({length: 8}, () => new Array(8).fill(0)), Atb = new Array(8).fill(0);
  for (let i = 0; i < A.length; i++) for (let r = 0; r < 8; r++) {
    Atb[r] += A[i][r] * b[i];
    for (let c = 0; c < 8; c++) AtA[r][c] += A[i][r] * A[i][c];
  }
  const h = solveLinear(AtA, Atb);
  if (!h || h.some(v => !isFinite(v))) return null;
  return h.concat([scale]);            // 9th entry carries the scale back out
}

function courtToImage(H, x, y) {
  const s = H[8], X = x / COURT_L, Y = y / COURT_L, w = H[6] * X + H[7] * Y + 1;
  return bendOut([(H[0] * X + H[1] * Y + H[2]) / w * s, (H[3] * X + H[4] * Y + H[5]) / w * s], H[9], s, H[10]);
}
/* An ultra-wide lens bends the court lines. One number, fitted to all eight taps; mirrors court.py (_straighten,
   _measure_bend) so the green lines show what the analysis will use. w, h: the frame. */
const MAX_BEND = 0.3, BEND_MUST_EXPLAIN = 0.5, BEND_MIN_MISFIT = 3 / 1280;
function straighten([x, y], bend, w, h) {
  const dx = x - w / 2, dy = y - h / 2, k = Math.max(1 - bend * (dx * dx + dy * dy) / (w * w / 4), 0.2);
  return [w / 2 + dx / k, h / 2 + dy / k];
}
function bendOut(p, bend, w, h) {
  if (!bend) return p;
  const ux = p[0] - w / 2, uy = p[1] - h / 2;
  let k = 1;
  for (let i = 0; i < 20; i++) k = Math.max(1 - bend * k * k * (ux * ux + uy * uy) / (w * w / 4), 0.2);
  return [w / 2 + ux * k, h / 2 + uy * k];
}
function fitCourt(pairs, w, h) {
  const fit = bend => {
    const flat = pairs.map(([c, p]) => [c, straighten(p, bend, w, h)]), H = fitHomography(flat, w);
    return H && { H, bend, off: reprojectionErrors(H, flat).reduce((s, e) => s + e * e, 0) / pairs.length };
  };
  const straight = fit(0);
  if (!straight) return null;
  let best = straight;
  if (pairs.length === 8 && Math.sqrt(straight.off) > BEND_MIN_MISFIT * w) {
    for (let i = 1; i <= 60; i++) { const f = fit(MAX_BEND * i / 60); if (f && f.off < best.off) best = f; }
    if (best.off > (1 - BEND_MUST_EXPLAIN) * straight.off) best = straight;
  }
  return best.H.concat([best.bend, h]);
}
// how far each tap is from where the fitted court says that point should be (image px)
function reprojectionErrors(H, pairs) {
  return pairs.map(([c, p]) => { const q = courtToImage(H, c[0], c[1]); return Math.hypot(q[0] - p[0], q[1] - p[1]); });
}
function worstIndex(errs) { return errs.reduce((bi, e, i) => e > errs[bi] ? i : bi, 0); }

// Image pixels per foot of court in the direction it is most squashed, at (x, y): a low camera sees the
// far side as a sliver, and a step there moves a player by less than a pixel.
function pxPerFoot(H, x, y) {
  const e = 0.5, a = courtToImage(H, x - e, y), b = courtToImage(H, x + e, y), c = courtToImage(H, x, y - e), d = courtToImage(H, x, y + e);
  const p = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2, q = (d[0] - c[0]) ** 2 + (d[1] - c[1]) ** 2;
  const r = (b[0] - a[0]) * (d[0] - c[0]) + (b[1] - a[1]) * (d[1] - c[1]);
  return Math.sqrt(Math.max(0, (p + q) / 2 - Math.sqrt(((p - q) / 2) ** 2 + r * r)));
}
const inFrame = (p, w, h) => p.every(isFinite) && p[0] >= 0 && p[0] <= w && p[1] >= 0 && p[1] <= h;
// What a camera position will cost, before the match is played. Thresholds from two recordings: the pro
// clip that tracks well has 4.9 px/ft at its worst corner; a phone low on the sideline had 1.0.
const DETAIL_GOOD = 4, DETAIL_POOR = 2;
function courtCheck(H, w, h) {
  const items = [], add = (level, text) => items.push({level, text});
  if (w < h) add('poor', 'Turn the phone sideways: upright video leaves most of the court out.');
  const out = CAL_CORNER_TARGETS.filter(([x, y]) => !inFrame(courtToImage(H, x, y), w, h)).length;
  if (out) add(out > 1 ? 'poor' : 'ok', (out === 1 ? 'One corner is' : out + ' corners are') + ' cut off. Move back or use a wider lens.');
  else add('good', 'The whole court is in the picture.');
  const ends = [[10, -8], [10, COURT_L + 8]].filter(([x, y]) => !inFrame(courtToImage(H, x, y), w, h)).length;
  if (ends) add('ok', 'No room behind ' + (ends === 2 ? 'the baselines' : 'one baseline') + ': players step out of the picture there, and those moments are lost.');
  else add('good', 'There is room to see players behind both baselines.');
  const detail = Math.min(...CAL_CORNER_TARGETS.map(([x, y]) => pxPerFoot(H, x, y))) * 720 / h;
  if (detail < DETAIL_POOR) add('poor', 'The camera is too low, so the far side is squashed flat. Raise it: 8 ft or more makes the biggest difference.');
  else if (detail < DETAIL_GOOD) add('ok', 'A little higher would show the far side better.');
  else add('good', 'High enough to see the far side clearly.');
  const a = courtToImage(H, 0, 22), b = courtToImage(H, COURT_W, 22);
  if (Math.abs(b[1] - a[1]) > Math.abs(b[0] - a[0])) add('ok', 'Filming from the side works for rallies and positions. Behind a baseline is better for tracking the ball.');
  const verdict = items.some(i => i.level === 'poor') ? 'poor' : items.some(i => i.level === 'ok') ? 'ok' : 'good';
  return {verdict, detail, items};
}
// Taps from one frame moved to another of the same shape; null when the shapes differ (different framing).
function rescaleTaps(points, from, to) {
  if (!from || Math.abs(from[0] / from[1] - to[0] / to[1]) > 0.01) return null;
  return points.map(([x, y]) => [x * to[0] / from[0], y * to[1] / from[1]]);
}

if (typeof module !== 'undefined') module.exports = {CAL_CORNER_TARGETS, CAL_KITCHEN_TARGETS, COURT_LINES, fitHomography, fitCourt, courtToImage, reprojectionErrors, worstIndex, pxPerFoot, courtCheck, rescaleTaps};
