"""The santa that flies across the page.

Inline SVG, not an emoji and not an image file: it scales to any size, costs no
request, needs no ``img-src`` beyond what the pages already allow, and looks the
same on every device -- emoji rendering differs wildly between platforms, and
there is no emoji for "santa on a sledge pulled by reindeer" at all.

CSS has no randomness, so the variation comes from here: each flight gets its
own height, direction, speed, scale and head start, re-rolled on every page
render. Several sleighs with different offsets mean passes happen at varied
times and places rather than on one fixed loop.
"""

import random

from markupsafe import Markup

#: How many sleighs are in flight at once. More than a couple is clutter.
FLIGHTS = 3

CSS = """
/* Sleighs crossing the page. position:fixed and pointer-events:none so they
   can never affect layout or swallow a tap; translate well past both edges so
   each pass starts and ends fully offscreen. Custom properties are set per
   element from the server -- see decor.santa_markup(). */
.sleigh{
  position:fixed;left:0;top:0;z-index:0;
  pointer-events:none;user-select:none;
  width:var(--w);height:auto;
  will-change:transform;
  animation:sleigh-fly var(--dur) linear var(--delay) infinite;
  opacity:.95;
}
@keyframes sleigh-fly{
  0%  {transform:translate(var(--x0),var(--y0)) scaleX(var(--flip))}
  50% {transform:translate(50vw,var(--ym)) scaleX(var(--flip))}
  100%{transform:translate(var(--x1),var(--y1)) scaleX(var(--flip))}
}
@media (prefers-reduced-motion:reduce){
  .sleigh{display:none}
}
"""

#: Santa on a sledge behind a reindeer, drawn once and reused. viewBox is wide
#: and short because the whole thing is a horizontal silhouette in flight.
_SVG = """
<svg class="sleigh" aria-hidden="true" focusable="false" viewBox="0 0 220 90"
     xmlns="http://www.w3.org/2000/svg" style="{style}">
  <g fill="none" stroke="#0d1b2a" stroke-width="2"
     stroke-linecap="round" stroke-linejoin="round">
    <!-- reins -->
    <path d="M150 44 C132 36 120 36 104 42" stroke="#6b4a2f"/>
    <!-- reindeer: body, neck, head, antlers, legs, tail -->
    <g fill="#8b5e34" stroke="#5d3c1f">
      <ellipse cx="68" cy="50" rx="30" ry="14"/>
      <path d="M92 42 C98 32 100 26 98 20 L104 20 C108 28 106 36 100 44 Z"/>
      <ellipse cx="103" cy="18" rx="11" ry="8"/>
    </g>
    <g stroke="#5d3c1f" stroke-width="2.4" fill="none">
      <path d="M98 11 C96 4 92 2 88 3 M98 11 C99 5 102 2 105 3"/>
      <path d="M108 11 C110 4 114 2 118 3 M108 11 C108 5 105 2 102 3"/>
      <path d="M46 60 L38 78 M58 62 L54 80 M78 62 L82 80 M90 60 L96 78"/>
      <path d="M38 48 C30 44 26 48 28 54"/>
    </g>
    <circle cx="112" cy="18" r="3" fill="#d2392b" stroke="#a02a1f"/>
    <circle cx="105" cy="15" r="1.4" fill="#0d1b2a" stroke="none"/>
    <!-- sledge -->
    <g fill="#c0392b" stroke="#7d2318">
      <path d="M140 46 L206 46 C208 56 204 64 194 64 L150 64 C142 64 138 56 140 46 Z"/>
      <path d="M140 46 C136 38 140 32 148 32 L152 46 Z"/>
    </g>
    <path d="M138 68 L206 68 C212 68 214 62 212 58" stroke="#8c6b2f"
          stroke-width="3"/>
    <path d="M150 64 L150 68 M194 64 L194 68" stroke="#8c6b2f" stroke-width="3"/>
    <!-- sack -->
    <g fill="#2e7d32" stroke="#1b5e20">
      <path d="M176 46 C172 34 180 26 190 28 C200 30 202 42 198 46 Z"/>
    </g>
    <!-- santa: boot, coat, belt, arm, beard, face, hat -->
    <g fill="#d2392b" stroke="#8e2018">
      <path d="M150 46 C148 34 154 26 162 26 C170 26 175 34 174 46 Z"/>
      <path d="M160 26 C158 20 161 15 166 15 C171 15 174 20 172 26 Z"/>
    </g>
    <path d="M150 40 L174 40" stroke="#2b2b2b" stroke-width="3"/>
    <path d="M168 32 C176 30 180 34 182 38" stroke="#8e2018" stroke-width="5"
          fill="none"/>
    <ellipse cx="167" cy="17" rx="6" ry="5.5" fill="#f3d2a7" stroke="#c8a176"/>
    <path d="M161 19 C162 27 172 27 173 19 C170 22 164 22 161 19 Z"
          fill="#f7f3e8" stroke="#cfcabc"/>
    <g fill="#d2392b" stroke="#8e2018">
      <path d="M159 12 C160 5 166 2 171 4 C176 6 177 10 175 13 Z"/>
    </g>
    <circle cx="176" cy="4" r="3.2" fill="#f7f3e8" stroke="#cfcabc"/>
    <path d="M158 13 L176 13" stroke="#f7f3e8" stroke-width="3.5"/>
  </g>
</svg>
"""


def _flight_style() -> str:
    """One randomised flight as CSS custom properties.

    A negative delay starts the sleigh partway through its pass, so a page load
    does not begin with every sleigh queued up offscreen.
    """
    rightwards = random.random() < 0.5
    start, end = ("-30vw", "125vw") if rightwards else ("125vw", "-30vw")
    top = random.randint(4, 74)
    return ";".join(
        (
            f"--x0:{start}",
            f"--x1:{end}",
            f"--y0:{top}vh",
            # A gentle arc rather than a straight line across.
            f"--ym:{max(2, top - random.randint(3, 11))}vh",
            f"--y1:{min(80, top + random.randint(-6, 8))}vh",
            f"--dur:{random.randint(16, 44)}s",
            f"--delay:-{random.randint(0, 40)}s",
            f"--w:{random.randint(90, 180)}px",
            # The artwork faces left; flip it when travelling right.
            f"--flip:{-1 if rightwards else 1}",
        )
    )


def santa_markup() -> Markup:
    """Markup for every sleigh in flight, each with its own random path.

    Trusted, self-authored markup, so it is wrapped in ``Markup`` to survive
    autoescaping. Nothing from a participant goes anywhere near it.
    """
    return Markup("".join(_SVG.format(style=_flight_style()) for _ in range(FLIGHTS)))
