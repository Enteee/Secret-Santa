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

CSS = """
/* The sleigh crossing the page. position:fixed and pointer-events:none so it
   can never affect layout or swallow a tap; it starts and ends well past the
   edges so each pass is fully offscreen at both ends. The custom properties
   are set per render by decor.santa_markup(). */
.sleigh{
  position:fixed;left:0;top:0;z-index:0;
  pointer-events:none;user-select:none;
  width:var(--w);height:auto;
  will-change:transform;
  animation:sleigh-fly var(--dur) linear var(--delay) infinite;
  opacity:.95;
}
/* A diagonal, with a slight arc through the middle so it reads as flight
   rather than a slide. scaleX flips the artwork when travelling left. */
@keyframes sleigh-fly{
  0%  {transform:translate(var(--x0),var(--y0)) scaleX(var(--flip))}
  50% {transform:translate(var(--xm),var(--ym)) scaleX(var(--flip))}
  100%{transform:translate(var(--x1),var(--y1)) scaleX(var(--flip))}
}
@media (prefers-reduced-motion:reduce){
  .sleigh{display:none}
}
"""

#: Santa on a sledge behind a reindeer. Drawn facing right; see the module
#: docstring before moving anything.
_SVG = """
<svg class="sleigh" aria-hidden="true" focusable="false" viewBox="0 0 230 100"
     xmlns="http://www.w3.org/2000/svg" style="{style}">
  <g stroke-linecap="round" stroke-linejoin="round" stroke-width="2">
    <!-- sack, at the back of the sledge -->
    <path d="M20 52 C16 38 24 30 34 32 C44 34 46 48 42 52 Z"
          fill="#2e7d32" stroke="#1b5e20"/>
    <!-- sledge body and runner, front curling up on the right -->
    <path d="M16 50 L92 50 C94 62 88 70 78 70 L26 70 C18 70 14 60 16 50 Z"
          fill="#c0392b" stroke="#7d2318"/>
    <path d="M14 78 L92 78 C104 78 108 70 104 62" fill="none" stroke="#b8860b"
          stroke-width="3.2"/>
    <path d="M26 70 L26 78 M78 70 L78 78" stroke="#b8860b" stroke-width="3.2"/>
    <!-- santa: coat, belt, arm holding the reins, beard, face, hat -->
    <path d="M52 50 C50 36 56 28 64 28 C72 28 78 36 76 50 Z"
          fill="#d2392b" stroke="#8e2018"/>
    <path d="M52 44 L76 44" stroke="#2b2b2b" stroke-width="3"/>
    <path d="M74 34 C84 33 90 36 96 40" fill="none" stroke="#d2392b"
          stroke-width="5.5"/>
    <path d="M74 34 C84 33 90 36 96 40" fill="none" stroke="#8e2018"
          stroke-width="1.2"/>
    <ellipse cx="66" cy="22" rx="6.5" ry="6" fill="#f3d2a7" stroke="#c8a176"/>
    <path d="M59 24 C60 33 72 33 73 24 C69 28 63 28 59 24 Z"
          fill="#f7f3e8" stroke="#cfcabc"/>
    <path d="M57 16 C58 8 65 4 71 6 C77 8 78 13 76 17 Z"
          fill="#d2392b" stroke="#8e2018"/>
    <path d="M56 17 L77 17" stroke="#f7f3e8" stroke-width="3.6"/>
    <circle cx="78" cy="7" r="3.4" fill="#f7f3e8" stroke="#cfcabc"/>
    <!-- reins, from santa's hand to the harness -->
    <path d="M96 40 C118 30 140 28 168 36" fill="none" stroke="#6b4a2f"
          stroke-width="1.8"/>
    <!-- reindeer: tail, body, legs, neck, head, antlers, nose -->
    <path d="M130 50 C122 46 118 50 120 56" fill="none" stroke="#5d3c1f"
          stroke-width="2.4"/>
    <ellipse cx="158" cy="58" rx="28" ry="13" fill="#8b5e34" stroke="#5d3c1f"/>
    <path d="M140 70 L134 88 M152 71 L149 89 M170 71 L174 89 M181 69 L188 86"
          fill="none" stroke="#5d3c1f" stroke-width="2.6"/>
    <path d="M178 50 C186 40 190 34 190 28 L198 28 C198 36 196 44 188 52 Z"
          fill="#8b5e34" stroke="#5d3c1f"/>
    <ellipse cx="200" cy="25" rx="12" ry="8.5" fill="#8b5e34" stroke="#5d3c1f"/>
    <path d="M191 17 C188 9 183 6 179 8 M191 17 C192 10 190 6 186 4"
          fill="none" stroke="#5d3c1f" stroke-width="2.4"/>
    <path d="M201 15 C200 7 204 3 209 4 M201 15 C204 9 208 7 212 8"
          fill="none" stroke="#5d3c1f" stroke-width="2.4"/>
    <ellipse cx="193" cy="20" rx="3.2" ry="4.4" fill="#7a5130" stroke="#5d3c1f"
             stroke-width="1.4"/>
    <circle cx="202" cy="22" r="1.6" fill="#0d1b2a" stroke="none"/>
    <circle cx="211" cy="27" r="4" fill="#d2392b" stroke="#a02a1f"/>
  </g>
</svg>
"""


def _flight_style() -> str:
    """One randomised diagonal pass as CSS custom properties.

    A negative delay starts the sleigh partway through its pass, so a page load
    does not always begin with an empty sky.
    """
    rightwards = random.random() < 0.5
    x0, x1 = ("-32vw", "128vw") if rightwards else ("128vw", "-32vw")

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
            f"--delay:-{random.randint(0, 30)}s",
            f"--w:{random.randint(110, 190)}px",
            # The artwork faces right, so only a leftward pass is mirrored.
            f"--flip:{1 if rightwards else -1}",
        )
    )


def santa_markup() -> Markup:
    """The sleigh, with a freshly randomised flight path.

    Trusted, self-authored markup, so it is wrapped in ``Markup`` to survive
    autoescaping. Nothing from a participant goes anywhere near it.
    """
    return Markup(_SVG.format(style=_flight_style()))
