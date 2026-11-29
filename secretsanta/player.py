"""A mute toggle for the background music.

One control, pinned top right: a single 44px round button (Apple's minimum
target), inside the safe-area insets so a notch or a rounded corner never
clips it. There was a volume slider here too and it is gone deliberately --
beside the heading it cost width a 390px screen cannot spare, and the volume
it offered is already under the device's own keys.

Two things here are less obvious than they look:

* **The level is set in script, not left at the element's default.** The audio
  element would otherwise start at full volume, and a link opened in company
  should not blare. ``DEFAULT_VOLUME`` is applied on load -- which is why this
  script has to run before the one that starts playback.
* **The preference has to outlive the document.** Without JavaScript the add-a-
  wish form falls back to a normal POST and the page reloads; muting and then
  having the music come back would be infuriating. The choice lives in
  ``localStorage`` and is reapplied on load.

``HTMLMediaElement.volume`` is read-only on iOS, by design -- Apple reserves
volume for the hardware buttons -- so the level is applied through a Web Audio
``GainNode`` when the property will not take. ``muted`` itself is honoured
everywhere, so the button works regardless.
"""

CSS = """
/* Fixed top right, clear of the safe-area insets. z-index above the sleigh
   (0) and the card, so it stays reachable while anything else scrolls. */
.player{
  position:fixed;z-index:20;
  top:max(.5rem,env(safe-area-inset-top));
  right:max(.5rem,env(safe-area-inset-right));
  display:flex;align-items:center;
  padding:.25rem;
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

@media (min-width:40em){
  .player{top:max(.9rem,env(safe-area-inset-top));
          right:max(.9rem,env(safe-area-inset-right))}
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
</div>
"""

JS = """(function () {
  "use strict";

  var audio = document.getElementById("bgm");
  var player = document.getElementById("player");
  var mute = document.getElementById("mute");
  if (!audio || !player || !mute) { return; }

  /* The controls are markup-hidden so that a page without this script never
     shows a button that cannot work. */
  player.hidden = false;

  var KEY_MUTED = "ss.muted";
  /* Background music, not a performance: it plays under whatever else is going
     on in the room, and a link opened in company should not blare. There is no
     slider any more, so this is the level -- the device's own volume keys are
     the fine adjustment. */
  var DEFAULT_VOLUME = 30;

  function remember(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* private mode */ }
  }
  function recall(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  /* iOS makes HTMLMediaElement.volume read-only, so setting it silently does
     nothing. Detect that by writing a value and reading it back, and fall
     back to a Web Audio gain stage, which iOS does respect. The graph is
     built lazily: constructing an AudioContext before a user gesture gets it
     suspended, and on some browsers routing through one also blocks autoplay. */
  var gain = null;
  var context = null;
  var volumeIsWritable = null;
  var pendingVolume = null;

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

  /* Build the graph only once a gesture has happened, never at load.
     Routing the element through a MediaElementSource hands playback to the
     AudioContext -- and on iOS a context created without a gesture starts
     suspended, so doing this eagerly silences the audio outright instead of
     merely leaving it loud. Deferring it means playback starts normally and
     the level is corrected a moment later, on the same tap that unblocks it. */
  function buildGraph() {
    if (gain || !unlocked) { return null; }
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) { return null; }
    try {
      context = new Ctx();
      var source = context.createMediaElementSource(audio);
      gain = context.createGain();
      source.connect(gain);
      gain.connect(context.destination);
    } catch (e) {
      context = null;
      gain = null;
    }
    return gain;
  }

  function applyVolume(fraction) {
    if (canSetVolume()) {
      audio.volume = fraction;
      return;
    }
    /* iOS: volume is read-only there, so the level has to come from a gain
       node -- which cannot exist yet if nobody has tapped. Remember it. */
    pendingVolume = fraction;
    var node = buildGraph();
    if (node) { node.gain.value = fraction; }
  }

  /* The first gesture is what makes audio possible at all on a phone. Resume
     the context if one exists, build it if it was deferred, and re-apply the
     level we wanted all along. */
  var unlocked = false;
  var gestures = ["pointerdown", "keydown", "touchstart"];
  function unlock() {
    unlocked = true;
    for (var i = 0; i < gestures.length; i++) {
      document.removeEventListener(gestures[i], unlock);
    }
    if (pendingVolume !== null) {
      var node = buildGraph();
      if (node) { node.gain.value = pendingVolume; }
    }
    if (context && context.state === "suspended" && context.resume) {
      context.resume();
    }
  }
  for (var g = 0; g < gestures.length; g++) {
    document.addEventListener(gestures[g], unlock, { passive: true });
  }

  function applyMuted(muted) {
    audio.muted = muted;
    player.classList.toggle("is-muted", muted);
    mute.setAttribute("aria-pressed", muted ? "true" : "false");
    mute.setAttribute(
      "aria-label", muted ? "Musik einschalten" : "Musik stummschalten"
    );
  }

  /* Set the level before anything plays, and restore the previous choice. A
     reload happens on the no-JS add path and whenever someone reopens their
     link, and coming back to music after deliberately silencing it would be
     obnoxious. */
  applyVolume(DEFAULT_VOLUME / 100);
  applyMuted(recall(KEY_MUTED) === "1");

  mute.addEventListener("click", function () {
    var muted = !audio.muted;
    applyMuted(muted);
    remember(KEY_MUTED, muted ? "1" : "0");
  });
})();
"""
