"""Mute toggle and volume slider for the background music.

Pinned top right, above everything, and sized for a thumb first: the mute
button is a 44px square (Apple's minimum target) and the slider presents a
26px-tall hit area with an 18px thumb. The cluster sits inside the safe-area
insets, so a notch or a rounded corner never clips it, and the slider stays
narrow on a phone because width is the scarce resource there.

Two things here are less obvious than they look:

* **iOS ignores ``HTMLMediaElement.volume``.** It is read-only on iPhone, by
  design -- Apple reserves volume for the hardware buttons. A slider wired
  straight to ``audio.volume`` therefore does nothing on exactly the devices
  this page is built for. So the script feature-detects it and, when the
  property will not take, routes the audio through a Web Audio ``GainNode``
  instead, which iOS does honour.
* **The preference has to outlive the document.** Without JavaScript the add-a-
  wish form falls back to a normal POST and the page reloads; muting and then
  having the music come back at full volume would be infuriating. Both values
  live in ``localStorage`` and are reapplied on load.
"""

CSS = """
/* Fixed top right, clear of the safe-area insets. z-index above the sleigh
   (0) and the card, so it stays reachable while anything else scrolls. */
.player{
  position:fixed;z-index:20;
  top:max(.5rem,env(safe-area-inset-top));
  right:max(.5rem,env(safe-area-inset-right));
  display:flex;align-items:center;gap:.4rem;
  padding:.3rem .5rem .3rem .3rem;
  border-radius:999px;
  background:rgba(8,20,34,.72);
  border:1px solid rgba(247,243,232,.14);
  backdrop-filter:blur(6px);
}
.player button{
  display:grid;place-items:center;
  width:44px;height:44px;padding:0;
  border:0;border-radius:999px;
  background:transparent;color:var(--ink);
  cursor:pointer;touch-action:manipulation;
  -webkit-tap-highlight-color:transparent;
}
.player button:focus-visible{outline:2px solid var(--gold);outline-offset:2px}
.player svg{width:22px;height:22px;display:block;fill:none;
  stroke:currentColor;stroke-width:2;
  stroke-linecap:round;stroke-linejoin:round}
.player .off{display:none}
.player.is-muted .on{display:none}
.player.is-muted .off{display:block}
.player.is-muted button{color:var(--muted)}

/* The slider. Narrow by default because screen width is the scarce resource on
   a phone; it grows once there is room. */
.player input[type=range]{
  -webkit-appearance:none;appearance:none;
  width:84px;height:26px;margin:0;
  background:transparent;cursor:pointer;
}
.player input[type=range]::-webkit-slider-runnable-track{
  height:5px;border-radius:999px;background:rgba(247,243,232,.26)}
.player input[type=range]::-moz-range-track{
  height:5px;border-radius:999px;background:rgba(247,243,232,.26)}
.player input[type=range]::-webkit-slider-thumb{
  -webkit-appearance:none;appearance:none;
  width:18px;height:18px;margin-top:-6.5px;border-radius:50%;
  background:var(--gold);border:2px solid #0b1f33}
.player input[type=range]::-moz-range-thumb{
  width:18px;height:18px;border-radius:50%;
  background:var(--gold);border:2px solid #0b1f33}
.player input[type=range]:focus-visible{outline:2px solid var(--gold);
  outline-offset:4px;border-radius:999px}
.player.is-muted input[type=range]{opacity:.4}

@media (min-width:40em){
  .player{top:max(.9rem,env(safe-area-inset-top));
          right:max(.9rem,env(safe-area-inset-right))}
  .player input[type=range]{width:120px}
}
"""

#: The control cluster. ``hidden`` until the script claims it: without
#: JavaScript these controls would do nothing at all, and a dead button is
#: worse than no button.
MARKUP = """
<div class="player" id="player" hidden>
  <button type="button" id="mute" aria-pressed="false" aria-label="Musik stummschalten">
    <svg class="on" viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 9v6h4l5 4V5L8 9H4Z"/>
      <path d="M16.5 8.5a5 5 0 0 1 0 7"/>
      <path d="M19 6a8.5 8.5 0 0 1 0 12"/>
    </svg>
    <svg class="off" viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 9v6h4l5 4V5L8 9H4Z"/>
      <path d="m17 9 5 6M22 9l-5 6"/>
    </svg>
  </button>
  <input type="range" id="vol" min="0" max="100" step="1" value="30"
         aria-label="Lautstärke">
</div>
"""

JS = """(function () {
  "use strict";

  var audio = document.getElementById("bgm");
  var player = document.getElementById("player");
  var mute = document.getElementById("mute");
  var vol = document.getElementById("vol");
  if (!audio || !player || !mute || !vol) { return; }

  /* The controls are markup-hidden so that a page without this script never
     shows a button that cannot work. */
  player.hidden = false;

  var KEY_VOL = "ss.volume";
  var KEY_MUTED = "ss.muted";
  /* Background music, not a performance: it plays under whatever else is going
     on in the room, and a link opened in company should not blare. Keep this in
     step with the slider's value attribute in MARKUP. */
  var DEFAULT_VOLUME = 30;

  function remember(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* private mode */ }
  }
  function recall(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  /* iOS makes HTMLMediaElement.volume read-only, so a slider bound to it moves
     and does nothing. Detect that by writing a value and reading it back, and
     fall back to a Web Audio gain stage, which iOS does respect. The graph is
     built lazily: constructing an AudioContext before a user gesture gets it
     suspended, and on some browsers routing through one also blocks autoplay. */
  var gain = null;
  var volumeIsWritable = null;

  function canSetVolume() {
    if (volumeIsWritable === null) {
      var before = audio.volume;
      try {
        audio.volume = before === 0.5 ? 0.4 : 0.5;
        volumeIsWritable = audio.volume !== before;
      } catch (e) {
        volumeIsWritable = false;
      }
      audio.volume = before;
    }
    return volumeIsWritable;
  }

  function gainNode() {
    if (gain) { return gain; }
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) { return null; }
    try {
      var ctx = new Ctx();
      var source = ctx.createMediaElementSource(audio);
      gain = ctx.createGain();
      source.connect(gain);
      gain.connect(ctx.destination);
      if (ctx.state === "suspended" && ctx.resume) { ctx.resume(); }
    } catch (e) {
      gain = null;
    }
    return gain;
  }

  function applyVolume(fraction) {
    if (canSetVolume()) {
      audio.volume = fraction;
      return;
    }
    var node = gainNode();
    if (node) { node.gain.value = fraction; }
  }

  function applyMuted(muted) {
    audio.muted = muted;
    player.classList.toggle("is-muted", muted);
    mute.setAttribute("aria-pressed", muted ? "true" : "false");
    mute.setAttribute(
      "aria-label", muted ? "Musik einschalten" : "Musik stummschalten"
    );
  }

  /* Restore the previous choice. A reload happens on the no-JS add path and
     whenever someone reopens their link, and coming back to unmuted music at
     full volume after deliberately silencing it would be obnoxious. */
  var savedVol = parseInt(recall(KEY_VOL), 10);
  if (isNaN(savedVol) || savedVol < 0 || savedVol > 100) { savedVol = DEFAULT_VOLUME; }
  vol.value = String(savedVol);
  applyVolume(savedVol / 100);
  applyMuted(recall(KEY_MUTED) === "1");

  vol.addEventListener("input", function () {
    var fraction = Number(vol.value) / 100;
    applyVolume(fraction);
    remember(KEY_VOL, vol.value);
    /* Dragging to silence and back is the same intent as the button, so keep
       the two controls agreeing rather than leaving a muted icon over a
       raised slider. */
    if (fraction === 0 && !audio.muted) {
      applyMuted(true);
      remember(KEY_MUTED, "1");
    } else if (fraction > 0 && audio.muted) {
      applyMuted(false);
      remember(KEY_MUTED, "0");
    }
  });

  mute.addEventListener("click", function () {
    var muted = !audio.muted;
    applyMuted(muted);
    remember(KEY_MUTED, muted ? "1" : "0");
    if (!muted && Number(vol.value) === 0) {
      vol.value = String(DEFAULT_VOLUME);
      applyVolume(DEFAULT_VOLUME / 100);
      remember(KEY_VOL, String(DEFAULT_VOLUME));
    }
  });
})();
"""
