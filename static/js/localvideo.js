'use strict';
/* ---------------- frames from a video still on this phone ----------------
   Lets the court be marked while the upload runs, and a camera spot be checked without uploading at all.
   Resolves null when the browser can't decode the file; the caller then waits for the server's copy. */
function openLocalVideo(file) {
  return new Promise(resolve => {
    const v = document.createElement('video'), url = URL.createObjectURL(file);
    let settled = false;
    const end = ok => {
      if (settled) return;
      settled = true; clearTimeout(timer);
      if (ok) resolve({ video: v, w: v.videoWidth, h: v.videoHeight, duration: isFinite(v.duration) ? v.duration : null, close });
      else { close(); resolve(null); }
    };
    const close = () => { v.pause(); v.removeAttribute('src'); try { v.load(); } catch (e) {} v.remove(); URL.revokeObjectURL(url); };
    const timer = setTimeout(() => end(false), 8000);
    v.muted = true; v.playsInline = true; v.setAttribute('playsinline', ''); v.preload = 'auto';
    v.style.cssText = 'position:fixed;left:0;top:0;width:2px;height:2px;opacity:.01;pointer-events:none';   // iOS decodes nothing for a video off the page
    v.addEventListener('error', () => end(false));
    v.addEventListener('loadeddata', () => end(v.videoWidth > 0));
    document.body.appendChild(v);
    v.src = url;
    v.play().then(() => v.pause()).catch(() => {});   // iOS loads no frame until something asks to play
  });
}
// one frame as a canvas (which draws like an image); null if it never arrives
function localFrame(src, t) {
  return new Promise(resolve => {
    const v = src.video;
    let settled = false;
    const end = () => {
      if (settled) return;
      settled = true; clearTimeout(timer); v.removeEventListener('seeked', end);
      const c = document.createElement('canvas');
      c.width = src.w; c.height = src.h;
      try { c.getContext('2d').drawImage(v, 0, 0, src.w, src.h); } catch (e) { resolve(null); return; }
      c.complete = true;           // the calibration screen treats it as a loaded image
      resolve(c);
    };
    const timer = setTimeout(end, 3000);
    v.addEventListener('seeked', end);
    v.currentTime = Math.min(Math.max(t, 0.05), Math.max(0.05, (src.duration || 1) - 0.1));   // seeking to where it already is fires nothing
  });
}
