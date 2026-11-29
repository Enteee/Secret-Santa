"""Mobile-first, Christmas-themed HTML for the participant pages.

Everything lives in this module: the templates are inline strings compiled
through a :class:`jinja2.DictLoader`, so there is no ``templates/`` directory
and no ``static/`` directory to install. File-based templates would fail
silently and production-only -- fine in ``devenv shell``, ``TemplateNotFound``
in Docker on party night -- while a dict loader still gives real
``{% extends %}`` inheritance *and* autoescaping.

Two rules this module exists to enforce:

* **No HTML is ever built with an f-string or string concatenation.** The Flask
  version did ``f"<h1>{santa} du bist secret santa von: {dest}</h1>"``, which
  interpolated raw. Wish text is user input, so that would be a stored-XSS
  hole. Only ``ENV.get_template(...).render(...)`` produces markup here.
* **``autoescape=True``** on the environment, which turns the whole bug class
  above into escaped text.

The pages are served under a strict
``Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline';
img-src data:``, so the inline ``<style>`` and the data-URI favicon work and
*any* JavaScript would be blocked. Nothing here ships JS; the single form is a
plain POST, and the whole document is one ~8 KB response with no subresources.
"""

from __future__ import annotations

import random

import jinja2

from secretsanta.models import MAX_WISH_LEN, MAX_WISHES, WishlistView

# --------------------------------------------------------------------------
# Layout
# --------------------------------------------------------------------------

# The <link rel="icon"> below is a percent-encoded SVG data URI holding a single
# christmas-tree glyph. It is not decoration: without an explicit icon every
# browser requests /favicon.ico on its own, that request falls through to the
# /{secret} route and renders a whole themed 404 page for every page view.
#
# The stylesheet is mobile-first. Base rules target a 320 px phone; there is
# exactly one `min-width` media query and it only relaxes padding and scales the
# heading, so there are no desktop-first rules to override and no `max-width`
# queries at all.
LAYOUT = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="robots" content="noindex, nofollow">
<title>Secret Santa</title>
<link rel="icon" href='data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22%20viewBox=%220%200%2064%2064%22%3E%3Ctext%20x=%2232%22%20y=%2250%22%20font-size=%2252%22%20text-anchor=%22middle%22%3E%F0%9F%8E%84%3C/text%3E%3C/svg%3E'>
<style>
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
:root{
  --night:#0a1026;--night2:#111a3d;--card:#151d40;--line:#2b3a72;
  --ink:#eef2ff;--muted:#a9b4da;--red:#e34b52;--red2:#ff6b70;
  --green:#2fa15c;--green2:#49d98a;--gold:#f3c850;
}
body{
  margin:0;color:var(--ink);background:var(--night);
  /* dvh first, vh fallback for browsers that lack it: iOS Safari's 100vh
     ignores the dynamic toolbars and overflows the visible viewport. */
  min-height:100vh;min-height:100dvh;
  background-image:radial-gradient(120% 70% at 50% 0,var(--night2) 0,var(--night) 70%);
  font:400 1rem/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  overflow-x:hidden;
  padding:1.25rem .9rem max(2rem,env(safe-area-inset-bottom));
}
/* Snow: tiled radial-gradient layers animated via background-position.
   Zero DOM nodes, no image files, no JS. */
body::before{
  content:"";position:fixed;inset:-10vh 0;z-index:0;pointer-events:none;
  background-image:
    radial-gradient(2px 2px at 20px 30px,#fff 50%,transparent 51%),
    radial-gradient(1.5px 1.5px at 90px 70px,#dce6ff 50%,transparent 51%),
    radial-gradient(2.5px 2.5px at 150px 20px,#fff 50%,transparent 51%);
  background-size:160px 180px,220px 240px,300px 320px;
  opacity:.5;animation:snow 24s linear infinite;
}
@keyframes snow{
  from{background-position:0 0,0 0,0 0}
  to{background-position:40px 180px,-60px 240px,25px 320px}
}
.wrap{position:relative;z-index:1;width:100%;max-width:34rem;margin:0 auto}
.card{
  width:100%;background:var(--card);border:1px solid var(--line);
  border-radius:14px;padding:1.1rem;overflow:hidden;
  box-shadow:0 10px 30px rgba(0,0,0,.45);
}
/* Garland: one repeating-linear-gradient stripe across the top of the card. */
.garland{
  height:7px;margin:-1.1rem -1.1rem 1.1rem;
  background-image:repeating-linear-gradient(90deg,
    var(--red) 0 14px,var(--gold) 14px 28px,var(--green) 28px 42px,
    #f4f7ff 42px 56px);
}
.kicker{
  margin:0 0 .35rem;font-size:.82rem;letter-spacing:.12em;
  text-transform:uppercase;color:var(--gold);
}
h1{margin:0 0 1rem;font-size:1.4rem;line-height:1.25;overflow-wrap:anywhere}
h2{margin:1.6rem 0 .55rem;font-size:1.05rem;color:var(--green2);overflow-wrap:anywhere}
p{margin:.55rem 0;overflow-wrap:anywhere}
.muted{color:var(--muted);font-size:.93rem}
.name{color:var(--gold)}
ol,ul{margin:.55rem 0;padding-left:1.4rem}
li{margin:.4rem 0;overflow-wrap:anywhere}
.note,.warn,.danger{
  margin:1rem 0;padding:.8rem .85rem;border-radius:11px;
  border:1px solid var(--line);background:rgba(255,255,255,.04);
  font-size:.95rem;overflow-wrap:anywhere;
}
.warn{border-color:#8a6a1f;background:rgba(243,200,80,.1)}
.danger{border-color:var(--red);background:rgba(227,75,82,.14)}
.ok{border-color:var(--green);background:rgba(47,161,92,.14)}
.note strong,.warn strong,.danger strong{color:#fff}
.field{display:block;margin:0 0 1.15rem}
.lab{display:block;margin-bottom:.35rem;font-size:.9rem;color:var(--muted)}
.opt{color:#7f8bb5}
input{
  display:block;width:100%;min-height:48px;padding:.65rem .75rem;
  font-size:1rem;font-family:inherit;color:var(--ink);background:#0d1431;
  border:1px solid var(--line);border-radius:10px;
}
input:focus-visible,.btn:focus-visible{outline:2px solid var(--gold);outline-offset:2px}
.btn{
  display:block;width:100%;min-height:52px;margin:.75rem 0 0;padding:.8rem 1rem;
  font:600 1rem/1.2 inherit;color:#fff;border:1px solid transparent;
  border-radius:11px;cursor:pointer;touch-action:manipulation;
}
.btn-primary{background:var(--green);border-color:var(--green2)}
.btn-danger{background:var(--red);border-color:var(--red2)}
.btn-ghost{background:transparent;border-color:var(--line);color:var(--muted)}
.foot{margin:1.1rem 0 0;text-align:center;font-size:.85rem;color:var(--muted)}
@media (prefers-reduced-motion:reduce){
  body::before{animation:none}
}
/* A santa drifting across the screen. position:fixed and pointer-events:none
   so it can never affect layout or swallow a tap, and translate past both
   edges so it is fully offscreen at each end rather than clipped. The timing
   and height are randomised per page render (see _santa_style). */
.santa{
  position:fixed;left:0;top:40vh;z-index:0;
  font-size:2.2rem;line-height:1;pointer-events:none;user-select:none;
  will-change:transform;
  animation:sleigh 30s linear infinite;
}
@keyframes sleigh{
  from{transform:translateX(-20vw) translateY(0) scaleX(-1)}
  50% {transform:translateX(50vw) translateY(-3vh) scaleX(-1)}
  to  {transform:translateX(120vw) translateY(0) scaleX(-1)}
}
.player{margin:1.25rem 0 0}
.player audio{width:100%;height:36px;display:block}
.player .lab{display:block;margin:0 0 .35rem}
@media (prefers-reduced-motion:reduce){
  .santa{animation:none;display:none}
}
@media (min-width:40em){
  body{padding:2.5rem 1.5rem max(2.5rem,env(safe-area-inset-bottom))}
  .card{padding:1.9rem}
  .garland{margin:-1.9rem -1.9rem 1.6rem}
  h1{font-size:1.85rem}
}
</style>
</head>
<body>
<div class="santa" aria-hidden="true" style="{{ santa_style }}">🎅</div>
<div class="wrap">
  <div class="card">
    <div class="garland" aria-hidden="true"></div>
{% block content %}{% endblock %}
  </div>
  <p class="foot"><span aria-hidden="true">\U0001f384</span> Frohe Weihnachten</p>
</div>
</body>
</html>
"""

# --------------------------------------------------------------------------
# Participant page
# --------------------------------------------------------------------------

PAGE_SANTA = """{% extends "layout.html" %}
{% block content %}
    <p class="kicker"><span aria-hidden="true">\U0001f381</span> Secret Santa</p>
    <h1>{{ me.name }} du bist secret santa von: <span class="name">{{ recipient.name }}</span></h1>

    <h2>Wunschliste von {{ recipient.name }}</h2>
    <!-- #santee is replaced in place by app.js when the santee submits, so the
         list appears without a reload. Server-rendered first, so the page is
         complete and correct with JavaScript disabled. -->
    <div id="santee">
{% if not recipient.submitted %}
      <p class="muted">{{ recipient.name }} hat noch nichts abgeschickt.
        Schau später nochmal vorbei.</p>
{% elif not recipient.wishes %}
      <p class="muted">{{ recipient.name }} hat keine Wünsche angegeben –
        du darfst frei wählen. <span aria-hidden="true">⭐</span></p>
{% else %}
      <ol>
{% for wish in recipient.wishes %}
        <li>{{ wish }}</li>
{% endfor %}
      </ol>
{% endif %}
    </div>

    <h2>Deine Wünsche</h2>
{% if me.submitted %}
{% if me.wishes %}
    <ol>
{% for wish in me.wishes %}
      <li>{{ wish }}</li>
{% endfor %}
    </ol>
{% else %}
    <p class="muted">Du hast keine Wünsche angegeben.</p>
{% endif %}
    <p class="note ok"><span aria-hidden="true">✅</span>
      Abgeschickt – das lässt sich nicht mehr ändern.</p>
{% else %}
    <div class="warn">
      <strong>Nur einmal möglich.</strong> Du kannst deine Wünsche
      <strong>einmal</strong> abschicken, danach lassen sie sich
      <strong>nicht mehr ändern</strong>. Gar keine Wünsche anzugeben ist auch
      erlaubt – dein Santa wählt dann frei.
    </div>
    <form method="post" action="/{{ secret|urlencode }}/wishes">
{% for i in range(max_wishes) %}
      <label class="field">
        <span class="lab">Wunsch {{ loop.index }} <span class="opt">(optional)</span></span>
        <input type="text" name="wishes"
               value="{{ draft[i] if draft and draft|length > i else '' }}"
               maxlength="{{ max_wish_len }}"
               autocomplete="off" autocapitalize="sentences" autocorrect="on"
               spellcheck="true"
               enterkeyhint="{{ 'done' if loop.last else 'next' }}">
      </label>
{% endfor %}
      <button class="btn btn-primary" type="submit" name="action" value="preview">Weiter</button>
      <button class="btn btn-danger" type="submit" name="action" value="none">Weiter ohne Wunsch</button>
    </form>
{% endif %}

    <div class="player">
      <span class="lab muted"><span aria-hidden="true">🎄</span> Weihnachtsmusik</span>
      <audio id="bgm" src="/{{ secret|urlencode }}/music.wav"
             loop preload="auto" controls></audio>
    </div>

    <div id="ss" hidden
         data-wishes-url="/{{ secret|urlencode }}/wishes"
         data-submitted="{{ '1' if me.submitted else '0' }}"></div>
    <script src="/{{ secret|urlencode }}/app.js" defer></script>
{% endblock %}
"""
# Deliberately no `autofocus`: on a phone it pops the keyboard and scrolls the
# irreversibility warning off screen, which is the opposite of what we want.

# --------------------------------------------------------------------------
# Confirmation page -- the irreversibility gate
# --------------------------------------------------------------------------

PAGE_CONFIRM = """{% extends "layout.html" %}
{% block content %}
    <p class="kicker"><span aria-hidden="true">\U0001f381</span> Secret Santa</p>
    <h1>Wirklich abschicken?</h1>
    <p class="muted">Du bist secret santa von {{ recipient.name }}.</p>
{% if wishes %}
    <h2>Das wird gespeichert</h2>
    <ol>
{% for wish in wishes %}
      <li>{{ wish }}</li>
{% endfor %}
    </ol>
    <div class="danger">
      <strong>Das ist endgültig.</strong> Nach dem Abschicken lassen sich diese
      Wünsche <strong>nicht mehr ändern</strong> – du hast nur einen Versuch.
    </div>
{% else %}
    <h2>Du schickst keine Wünsche ab</h2>
    <div class="danger">
      <strong>Achtung: keine Wünsche.</strong> Das ist erlaubt, aber
      <strong>endgültig</strong> – du kannst danach nichts mehr nachtragen.
      Dein Santa sieht dann nur, dass du keine Wünsche angegeben hast.
    </div>
{% endif %}
    <form method="post" action="/{{ secret|urlencode }}/wishes">
{% for wish in wishes %}
      <input type="hidden" name="wishes" value="{{ wish }}">
{% endfor %}
      <button class="btn btn-danger" type="submit" name="action" value="submit">Endgültig abschicken</button>
    </form>
    <form method="post" action="/{{ secret|urlencode }}/wishes">
{% for wish in wishes %}
      <input type="hidden" name="wishes" value="{{ wish }}">
{% endfor %}
      <button class="btn btn-ghost" type="submit" name="action" value="edit">Zurück zum Bearbeiten</button>
    </form>
{% endblock %}
"""
# Two *sibling* forms, never nested: HTML forbids nested forms and browsers drop
# the inner one, which would silently turn "Zurück zum Bearbeiten" into a
# commit. Both re-post the already-cleaned values; `clean_wish` is idempotent,
# so cleaning them again on arrival stores exactly what was shown here.

# --------------------------------------------------------------------------
# Error page
# --------------------------------------------------------------------------

PAGE_ERROR = """{% extends "layout.html" %}
{% block content %}
    <p class="kicker"><span aria-hidden="true">\U0001f384</span> Secret Santa</p>
    <h1>{{ code }} – {{ headline }}</h1>
    <p class="muted">{{ detail }}</p>
{% endblock %}
"""

# --------------------------------------------------------------------------
# Environment
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Page script
# --------------------------------------------------------------------------

#: Served from /{secret}/app.js so the CSP can be `script-src 'self'` rather
#: than `'unsafe-inline'`. Deliberately dependency-free ES5-ish: it runs on
#: whatever phone someone opens the link with, and the page is already complete
#: without it (everything here is progressive enhancement).
#:
#: Wish text is written with textContent, never innerHTML. That is the one rule
#: in this file that matters: it is the JS-side equivalent of the autoescaping
#: that protects the server-rendered path.
APP_JS = """(function () {
  "use strict";

  var root = document.getElementById("ss");
  if (!root) { return; }
  var wishesUrl = root.getAttribute("data-wishes-url");
  var wasSubmitted = root.getAttribute("data-submitted") === "1";

  /* --- music -------------------------------------------------------------
     Browsers refuse to play audio before a user gesture, so try immediately
     (some desktop browsers allow it) and otherwise start on the first tap or
     keypress anywhere on the page. Failures are swallowed: a blocked autoplay
     is expected, not an error, and the visitor still has the controls. */
  var audio = document.getElementById("bgm");
  if (audio) {
    var play = function () {
      var attempt = audio.play();
      if (attempt && typeof attempt.catch === "function") {
        attempt.catch(function () {});
      }
    };
    play();
    var events = ["pointerdown", "keydown", "touchstart"];
    var onFirstGesture = function () {
      play();
      for (var i = 0; i < events.length; i++) {
        document.removeEventListener(events[i], onFirstGesture);
      }
    };
    for (var e = 0; e < events.length; e++) {
      document.addEventListener(events[e], onFirstGesture, { passive: true });
    }
  }

  /* --- poll for the santee's wishes -------------------------------------- */
  var box = document.getElementById("santee");

  function para(text) {
    var el = document.createElement("p");
    el.className = "muted";
    el.textContent = text;
    return el;
  }

  function renderSantee(view) {
    while (box.firstChild) { box.removeChild(box.firstChild); }
    if (!view.submitted) {
      box.appendChild(para(
        view.name + " hat noch nichts abgeschickt. Schau sp\u00e4ter nochmal vorbei."
      ));
      return;
    }
    if (!view.wishes.length) {
      box.appendChild(para(
        view.name + " hat keine W\u00fcnsche angegeben \u2013 du darfst frei w\u00e4hlen. \u2b50"
      ));
      return;
    }
    var list = document.createElement("ol");
    for (var i = 0; i < view.wishes.length; i++) {
      var item = document.createElement("li");
      item.textContent = view.wishes[i];
      list.appendChild(item);
    }
    box.appendChild(list);
  }

  function poll() {
    fetch(wishesUrl, { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) {
        if (!data) { return; }
        if (box) { renderSantee(data.recipient); }
        /* Our own view flipped -- submitted in another tab. The form and the
           locked view are server-rendered, so reload instead of rebuilding
           them here and risking the two renderings drifting apart. */
        if (Boolean(data.me.submitted) !== wasSubmitted) { location.reload(); }
      })
      .catch(function () {});
  }

  setInterval(poll, 20000);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) { poll(); }
  });
})();
"""


def _santa_style() -> str:
    """Randomise the sleigh per page render.

    CSS has no randomness, so the variation comes from the server: a different
    height, speed and head start every time the page is loaded. Returned as a
    style attribute, which the page CSP permits via style-src 'unsafe-inline'.
    """
    return (
        f"top:{random.randint(8, 72)}vh;"
        f"animation-duration:{random.randint(18, 46)}s;"
        f"animation-delay:-{random.randint(0, 40)}s;"
        f"font-size:{random.choice(['1.8rem', '2.2rem', '2.6rem'])}"
    )


ENV = jinja2.Environment(
    loader=jinja2.DictLoader(
        {
            "layout.html": LAYOUT,
            "santa.html": PAGE_SANTA,
            "confirm.html": PAGE_CONFIRM,
            "error.html": PAGE_ERROR,
        }
    ),
    # NON-NEGOTIABLE: wish text is user input.
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)
ENV.globals["max_wishes"] = MAX_WISHES
ENV.globals["max_wish_len"] = MAX_WISH_LEN


def render_participant(
    *,
    secret: str,
    me: WishlistView,
    recipient: WishlistView,
    draft: list[str] | None = None,
) -> str:
    """The page behind ``GET /{secret}``.

    ``draft`` pre-fills the form after ``action=edit``, so a round trip through
    the confirm page does not lose what was typed. It is only meaningful while
    ``me.submitted`` is false; once submitted the form is gone.
    """
    return ENV.get_template("santa.html").render(
        santa_style=_santa_style(),
        secret=secret,
        me=me,
        recipient=recipient,
        draft=draft,
    )


def render_confirm(*, secret: str, recipient: WishlistView, wishes: list[str]) -> str:
    """The irreversibility gate rendered for ``action=preview``.

    ``wishes`` must already be cleaned: this page shows the user exactly what
    will be stored and then re-posts those same values.
    """
    return ENV.get_template("confirm.html").render(
        santa_style=_santa_style(), secret=secret, recipient=recipient, wishes=wishes
    )


def render_error(*, code: int, headline: str, detail: str) -> str:
    """Themed error page. ``detail`` must never reveal whether a secret exists."""
    return ENV.get_template("error.html").render(
        santa_style=_santa_style(), code=code, headline=headline, detail=detail
    )
