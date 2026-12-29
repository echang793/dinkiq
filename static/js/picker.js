'use strict';
/* ---------------- choosing a video ----------------
   Picking from Photos on an iPhone, iOS converts the whole clip before the page hears anything: the sheet
   sits there with no progress, for minutes on a full game. Nothing here can shorten that, so #iosNote warns
   where the user taps, and the screen is kept on: a phone that locks mid-conversion starts it over. */
let picking = null;   // {onFile, onCancel} for the pick in progress
function isIOS() {
  return /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);  // iPads say Mac
}
function pickVideo(input, onFile, onCancel) {
  picking = { onFile, onCancel };
  if (!input._wired) {
    input._wired = true;
    input.addEventListener('change', () => { if (input.files[0]) picking.onFile(input.files[0]); });
    input.addEventListener('cancel', () => { releaseScreen(); if (picking.onCancel) picking.onCancel(); });
  }
  input.value = '';   // so choosing the same file again still counts as a change
  if (isIOS()) holdScreen();
  input.click();
}
$('iosNote').hidden = !isIOS();
