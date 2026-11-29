"""The santa that flies across the page.

Inline SVG, not an emoji and not an image file: it scales to any size, costs no
request, needs no ``img-src`` beyond what the pages already allow, and looks the
same on every device -- emoji rendering differs wildly between platforms, and
there is no emoji for "santa on a sledge pulled by a reindeer" at all.

The artwork faces **right**: sack, sledge, santa, reins, reindeer, nose, in
that order left to right. Getting this the wrong way round once already put the
sledge in front of the reindeer, which no amount of mirroring can fix -- so the
order above is the thing to preserve when editing the drawing.

CSS has no randomness, so the variation comes from here: every page render gets
a fresh diagonal, speed, size and head start.
"""

import random

from markupsafe import Markup

#: Fully offscreen at each end. See _flight_style for why the left one is a
#: percentage of the element rather than a viewport fraction.
OFF_LEFT = "calc(-100% - 4vw)"
OFF_RIGHT = "108vw"

CSS = """
/* The sleigh crossing the page. position:fixed and pointer-events:none so it
   can never affect layout or swallow a tap; it starts and ends well past the
   edges so each pass is fully offscreen at both ends. The custom properties
   are set per render by decor.santa_markup(). */
.sleigh{
  /* Behind the card (z-index 0), deliberately. On a phone the card fills
     almost the whole width, so the sleigh only ever shows as a glimpse down
     the margins -- which is the charm of it. Do not raise this. */
  position:fixed;left:0;top:0;z-index:0;
  pointer-events:none;user-select:none;
  width:var(--w);height:auto;
  will-change:transform;
  animation:sleigh-fly var(--dur) linear var(--delay) infinite;
  opacity:.95;
  /* Parcels fall past the bottom of the viewBox; an SVG clips to it by
     default, which would cut them off at a hard line mid-drop. */
  overflow:visible;
}
/* A diagonal, with a slight arc through the middle so it reads as flight
   rather than a slide. scaleX flips the artwork when travelling left. */
@keyframes sleigh-fly{
  0%  {transform:translate(var(--x0),var(--y0)) scaleX(var(--flip))}
  50% {transform:translate(var(--xm),var(--ym)) scaleX(var(--flip))}
  100%{transform:translate(var(--x1),var(--y1)) scaleX(var(--flip))}
}

/* Sub-animations. Each part moves on its own clock so the whole thing does not
   pulse in lockstep. transform-box:fill-box makes transform-origin resolve
   against the shape itself rather than the SVG viewport. */
.sleigh .leg{transform-box:fill-box;transform-origin:top center}
.sleigh .leg-a{animation:leg-swing .42s ease-in-out infinite alternate}
.sleigh .leg-b{animation:leg-swing .42s ease-in-out infinite alternate-reverse}
@keyframes leg-swing{from{transform:rotate(-15deg)}to{transform:rotate(15deg)}}

.sleigh .santa{transform-box:fill-box;transform-origin:center bottom;
  animation:santa-bob 1.1s ease-in-out infinite alternate}
@keyframes santa-bob{from{transform:translateY(0) rotate(-1.4deg)}
                     to{transform:translateY(-2.2px) rotate(1.4deg)}}

.sleigh .rig{transform-box:fill-box;transform-origin:center;
  animation:rig-bob 1.7s ease-in-out infinite alternate}
@keyframes rig-bob{from{transform:translateY(1.1px)}to{transform:translateY(-1.1px)}}

/* Parcels tumbling out of the sack, each on its own stagger. */
.sleigh .parcel{transform-box:fill-box;transform-origin:center;opacity:0;
  animation:parcel-drop 3.4s cubic-bezier(.35,0,.7,1) infinite}
.sleigh .parcel-2{animation-delay:1.1s}
.sleigh .parcel-3{animation-delay:2.3s}
@keyframes parcel-drop{
  0%  {opacity:0;transform:translate(0,0) rotate(0deg)}
  8%  {opacity:1}
  80% {opacity:1}
  100%{opacity:0;transform:translate(-34px,190px) rotate(260deg)}
}

@media (prefers-reduced-motion:reduce){
  .sleigh{display:none}
}
"""

#: Santa on a sledge behind a reindeer. Drawn facing right; see the module
#: docstring before moving anything.
_SVG = """
<svg class="sleigh" aria-hidden="true" focusable="false" viewBox="0 0 240 104"
     xmlns="http://www.w3.org/2000/svg" style="{style}">
  <g class="rig" stroke-linecap="round" stroke-linejoin="round" stroke-width="2">
    <!-- sack, riding at the back of the sledge -->
    <path d="M18 54 C14 40 22 32 32 34 C42 36 44 50 40 54 Z"
          fill="#2e7d32" stroke="#1b5e20"/>
    <path d="M24 34 C28 30 34 31 36 35" fill="none" stroke="#1b5e20"/>
    <!-- sledge: body, then the runner curling up at the front (right) -->
    <path d="M12 52 L90 52 C92 64 86 72 76 72 L24 72 C16 72 10 62 12 52 Z"
          fill="#c0392b" stroke="#7d2318"/>
    <path d="M14 52 L88 52" stroke="#e8694f" stroke-width="2.6"/>
    <path d="M10 82 L90 82 C104 82 108 72 102 64" fill="none" stroke="#c9961f"
          stroke-width="3.4"/>
    <path d="M26 72 L26 82 M76 72 L76 82" stroke="#c9961f" stroke-width="3.4"/>
    <!-- santa: coat, belt, arm on the reins, beard, face, hat -->
    <g class="santa">
    <path d="M50 52 C48 38 55 30 63 30 C71 30 78 38 76 52 Z"
          fill="#d2392b" stroke="#8e2018"/>
    <path d="M50 46 L76 46" stroke="#2b2b2b" stroke-width="3.2"/>
    <path d="M74 36 C83 34 89 37 95 41" fill="none" stroke="#d2392b"
          stroke-width="6"/>
    <ellipse cx="65" cy="23" rx="6.5" ry="6" fill="#f3d2a7" stroke="#c8a176"/>
    <path d="M58 25 C59 34 71 34 72 25 C68 29 62 29 58 25 Z"
          fill="#f7f3e8" stroke="#cfcabc"/>
    <path d="M56 17 C57 8 64 4 70 6 C76 8 77 14 75 18 Z"
          fill="#d2392b" stroke="#8e2018"/>
    <path d="M55 18 L76 18" stroke="#f7f3e8" stroke-width="3.6"/>
    <circle cx="77" cy="7" r="3.4" fill="#f7f3e8" stroke="#cfcabc"/>
    </g>
    <!-- parcels tumbling out of the sack -->
    <g>
      <g class="parcel parcel-1">
        <rect x="34" y="40" width="11" height="10" rx="2" fill="#e8c35a"
              stroke="#b08c22"/>
        <path d="M39.5 40 L39.5 50 M34 45 L45 45" stroke="#b03a2e"
              stroke-width="1.8"/>
      </g>
      <g class="parcel parcel-2">
        <rect x="30" y="42" width="9" height="9" rx="2" fill="#4a90d9"
              stroke="#2c6cb0"/>
        <path d="M34.5 42 L34.5 51 M30 46.5 L39 46.5" stroke="#f7f3e8"
              stroke-width="1.6"/>
      </g>
      <g class="parcel parcel-3">
        <rect x="37" y="43" width="10" height="9" rx="2" fill="#f7f3e8"
              stroke="#c0392b"/>
        <path d="M42 43 L42 52 M37 47.5 L47 47.5" stroke="#2e7d32"
              stroke-width="1.7"/>
      </g>
    </g>
    <!-- reins, hand to harness -->
    <path d="M95 41 C120 32 150 34 186 46" fill="none" stroke="#6b4a2f"
          stroke-width="1.8"/>
    <!-- reindeer, mid-gallop: hind legs trailing, forelegs reaching -->
    <path d="M151 52 C145 49 143 45 146 42" fill="none" stroke="#5d3c1f"
          stroke-width="3.4"/>
    <path d="M150 60 C148 46 161 40 175 40 C189 40 197 46 197 55
             C197 64 187 70 172 70 C159 70 152 68 150 60 Z"
          fill="#8b5e34" stroke="#5d3c1f"/>
    <path class="leg leg-a" d="M159 67 C151 75 144 79 137 80" fill="none"
          stroke="#7a5130" stroke-width="4.2"/>
    <path class="leg leg-b" d="M163 69 C158 78 155 85 156 91" fill="none"
          stroke="#5d3c1f" stroke-width="4.2"/>
    <path class="leg leg-b" d="M188 64 C195 72 201 77 208 79" fill="none"
          stroke="#7a5130" stroke-width="4.2"/>
    <path class="leg leg-a" d="M183 68 C186 77 189 84 194 89" fill="none"
          stroke="#5d3c1f" stroke-width="4.2"/>
    <path d="M190 48 C196 40 200 34 203 30" fill="none" stroke="#5d3c1f"
          stroke-width="9"/>
    <path d="M190 48 C196 40 200 34 203 30" fill="none" stroke="#8b5e34"
          stroke-width="6"/>
    <path d="M186 44 C189 50 192 53 196 54" fill="none" stroke="#7d2318"
          stroke-width="2.6"/>
    <path d="M198 36 C204 26 216 26 221 32 C225 37 222 44 215 45
             C208 46 201 42 198 36 Z" fill="#8b5e34" stroke="#5d3c1f"/>
    <path d="M205 26 C203 18 198 14 194 15 M205 26 C207 19 206 14 203 11"
          fill="none" stroke="#5d3c1f" stroke-width="2.4"/>
    <path d="M213 25 C213 17 217 13 222 14 M213 25 C216 19 221 16 225 17"
          fill="none" stroke="#5d3c1f" stroke-width="2.4"/>
    <path d="M200 29 C196 25 194 27 195 31 C196 34 199 34 201 32 Z"
          fill="#7a5130" stroke="#5d3c1f" stroke-width="1.4"/>
    <circle cx="211" cy="33" r="1.7" fill="#0d1b2a" stroke="none"/>
    <circle cx="223" cy="38" r="4.2" fill="#e03a2b" stroke="#a02a1f"/>
  </g>
</svg>
"""


def _flight_style() -> str:
    """One randomised diagonal pass as CSS custom properties.

    Only used when JavaScript is unavailable -- decor.JS takes the flight over
    and drives a fresh animation per lap. The delay is small and positive, never
    negative: a negative delay starts the sleigh partway along its path, which
    means it appears in the middle of the screen instead of flying in.
    """
    rightwards = random.random() < 0.5
    # OFF_LEFT is a percentage of the element's own width, not a slice of the
    # viewport: a translate() percentage resolves against the element itself.
    # "-32vw" was 125px on a 390px phone while the sleigh is up to 190px wide,
    # so ~65px of it sat on screen at the start of every lap and the sleigh
    # popped into existence instead of sliding in. OFF_RIGHT needs no such care
    # -- the element is positioned at left:0, so 108vw already clears it.
    x0, x1 = (OFF_LEFT, OFF_RIGHT) if rightwards else (OFF_RIGHT, OFF_LEFT)

    # A real diagonal: start and finish well apart vertically, climbing or
    # descending at random, not a horizontal slide with a wobble.
    descending = random.random() < 0.5
    high = random.randint(2, 26)
    low = random.randint(46, 76)
    y0, y1 = (high, low) if descending else (low, high)

    # Midpoint sits between the two, lifted a little for a shallow arc.
    ym = max(0, (y0 + y1) // 2 - random.randint(4, 12))

    return ";".join(
        (
            f"--x0:{x0}",
            f"--x1:{x1}",
            "--xm:48vw",
            f"--y0:{y0}vh",
            f"--ym:{ym}vh",
            f"--y1:{y1}vh",
            f"--dur:{random.randint(14, 34)}s",
            f"--delay:{random.randint(0, 6)}s",
            f"--w:{random.randint(110, 190)}px",
            # The artwork faces right, so only a leftward pass is mirrored.
            f"--flip:{1 if rightwards else -1}",
        )
    )


#: Re-rolls the flight on every lap. The server randomises the first pass, but
#: a CSS animation then repeats it forever -- so without this the sleigh really
#: does take the identical path every time. Served appended to the page script.
JS = """(function () {
  "use strict";

  var sleigh = document.querySelector(".sleigh");
  if (!sleigh || !sleigh.animate) { return; }
  if (window.matchMedia &&
      matchMedia("(prefers-reduced-motion: reduce)").matches) { return; }

  /* Must match decor.OFF_LEFT / decor.OFF_RIGHT. A translate() percentage
     resolves against the element, so this clears whatever width a lap picks. */
  var OFF_LEFT = "calc(-100% - 4vw)";
  var OFF_RIGHT = "108vw";

  /* Take the flight off CSS once, and drive one animation per lap from here.
     A CSS animation can only be re-randomised by rewriting the custom
     properties it reads, and --dur and --delay feed its *timeline*: editing
     either mid-flight moves the playhead rather than the path, which is what
     threw the sleigh into the middle of the screen on a reset. Restarting the
     CSS animation instead only traded that for a teardown glitch. A fresh
     animation per lap has no timeline to corrupt and no restart to glitch. */
  sleigh.style.animation = "none";

  function pick(lo, hi) { return lo + Math.floor(Math.random() * (hi - lo + 1)); }

  function frame(x, y, flip) {
    return "translate(" + x + ", " + y + "vh) scaleX(" + flip + ")";
  }

  /* Parked offscreen from the very first paint, so the sleigh is never seen
     sitting at the origin while it waits for its first lap. */
  sleigh.style.transform = frame(OFF_LEFT, 50, 1);

  function lap() {
    var rightwards = Math.random() < 0.5;
    var x0 = rightwards ? OFF_LEFT : OFF_RIGHT;
    var x1 = rightwards ? OFF_RIGHT : OFF_LEFT;
    var flip = rightwards ? 1 : -1;

    var descending = Math.random() < 0.5;
    var high = pick(2, 26);
    var low = pick(46, 76);
    var y0 = descending ? high : low;
    var y1 = descending ? low : high;
    var ym = Math.max(0, Math.round((y0 + y1) / 2) - pick(4, 12));

    sleigh.style.width = pick(110, 190) + "px";
    /* Both the start of this lap and -- because the animation has no fill --
       the resting place once it finishes. Both ends are offscreen, so the gap
       between laps shows nothing rather than a parked sleigh. */
    sleigh.style.transform = frame(x0, y0, flip);

    sleigh.animate(
      [
        { transform: frame(x0, y0, flip) },
        { transform: frame(pick(38, 58) + "vw", ym, flip), offset: 0.5 },
        { transform: frame(x1, y1, flip) }
      ],
      { duration: pick(14, 34) * 1000, easing: "linear" }
    ).onfinish = function () {
      setTimeout(lap, pick(400, 4000));
    };
  }

  setTimeout(lap, pick(300, 2500));
})();
"""


def santa_markup() -> Markup:
    """The sleigh, with a freshly randomised flight path.

    Trusted, self-authored markup, so it is wrapped in ``Markup`` to survive
    autoescaping. Nothing from a participant goes anywhere near it.
    """
    return Markup(_SVG.format(style=_flight_style()))
