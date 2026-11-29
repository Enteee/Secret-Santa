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

The pages are served under a strict ``Content-Security-Policy`` with
``script-src 'self'`` and no ``'unsafe-inline'``, so the inline ``<style>`` and
the data-URI favicon work while injected markup cannot execute. The one script
(``APP_JS``) is served from its own route for exactly that reason, and it is
pure progressive enhancement: the add-a-wish form is a plain POST, and with
JavaScript disabled it still works -- the server appends and answers a 303 back
to the page. The script intercepts that same submit and sends the identical
POST with ``fetch`` instead, so the page never navigates and the background
music is not torn down every time a wish is added.
"""

from __future__ import annotations

import jinja2
from markupsafe import Markup

from . import decor, player

from secretsanta.models import (
    MAX_WISH_LEN,
    REMOVAL_WINDOW,
    OwnWishlistView,
    WishlistView,
)


def _removal_window_label() -> str:
    """How long a wish stays removable, in German, derived from the constant.

    Derived rather than written out, so changing ``REMOVAL_WINDOW`` cannot
    leave the page promising the old figure -- the one number in the copy and
    the one the server enforces are the same number by construction.
    """
    total = int(REMOVAL_WINDOW.total_seconds())
    if total % 3600 == 0:
        hours = total // 3600
        return "eine Stunde" if hours == 1 else f"{hours} Stunden"
    minutes = total // 60
    return "eine Minute" if minutes == 1 else f"{minutes} Minuten"


#: Page copy, so German -- and the only place the window is worded.
REMOVAL_WINDOW_LABEL = _removal_window_label()

#: What a wish that can no longer be taken back says about itself. Quiet on
#: purpose: it is the normal end state of every wish, not a warning.
PERMANENT_LABEL = "bleibt stehen"


def remaining_label(seconds: int) -> str:
    """How much longer a wish can be removed, in German.

    Formatted from the seconds the server sent and nothing else -- there is no
    ``3`` in here, so this wording follows ``REMOVAL_WINDOW`` automatically.

    ``APP_JS`` carries the same three shapes so the ticking label and the
    server-rendered one cannot word the same duration differently; a test
    checks the two against each other. Truncated downwards at every step, like
    the server's own count, so it never promises a minute that is not there.
    """
    total = max(0, int(seconds))
    if total >= 3600:
        hours, minutes = total // 3600, (total % 3600) // 60
        if minutes:
            return f"noch {hours} Std. {minutes} Min."
        return f"noch {hours} Std."
    if total >= 60:
        return f"noch {total // 60} Min."
    return f"noch {total} Sek."


def removal_label(seconds: int) -> str:
    """What the remove button announces to a screen reader.

    The visible text is split across two lines inside the button, which reads
    as "Entfernen noch 2 Std. 41 Min." -- true but clipped. This says the
    whole thing: the action, and how long it stays available.
    """
    return f"Wunsch entfernen – {remaining_label(seconds)} möglich"


def provisional_label(seconds: int) -> str:
    """What the *santa* reads beside a wish that is not settled yet.

    Deliberately not the owner's wording. The owner is being told they can
    still take the wish back; the santa is being told not to go shopping on it
    yet. Same seconds, same formatter, different sentence.
    """
    return f"{remaining_label(seconds)} änderbar"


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
<!-- "noindex" used to live here. It was removed because several unfurlers,
     Facebook's among them, skip preview generation for a page that carries it
     -- and a link preview is a feature we want. It bought very little: these
     URLs are 89 bits of entropy and nothing links to them, so a crawler can
     only reach one if somebody published the link, by which point the secret
     is out regardless. "nofollow" stays: there is nothing here worth
     following, and it blocks no previews. -->
<meta name="robots" content="nofollow">
<title>Secret Santa</title>
<!-- Link preview. Deliberately says nothing: a participant link is a
     capability URL, so pasting one into a group chat shows this card to
     everyone in the room and to the provider's crawler. Naming the recipient
     here would spoil the surprise exactly as putting it in <title> would.
     og:image is absolute because scrapers do not resolve relative URLs. -->
<meta property="og:type" content="website">
<meta property="og:site_name" content="Secret Santa">
<meta property="og:locale" content="de_DE">
<meta property="og:title" content="Secret Santa">
<meta property="og:description" content="Dein persönlicher Link. Öffne ihn nur selbst – er verrät, wen du beschenkst.">
<meta name="description" content="Dein persönlicher Link. Öffne ihn nur selbst – er verrät, wen du beschenkst.">
{% if card_url %}
<meta property="og:image" content="{{ card_url }}">
<meta property="og:image:type" content="image/png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Verschneiter Nachthimmel mit einer Girlande">
<meta name="twitter:card" content="summary_large_image">
{% else %}
<meta name="twitter:card" content="summary">
{% endif %}
<meta name="theme-color" content="#07192a">
<link rel="icon" href='data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22%20viewBox=%220%200%2064%2064%22%3E%3Ctext%20x=%2232%22%20y=%2250%22%20font-size=%2252%22%20text-anchor=%22middle%22%3E%F0%9F%8E%84%3C/text%3E%3C/svg%3E'>
<style>
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
:root{
  --night:#0a1026;--night2:#111a3d;--card:#151d40;--line:#2b3a72;
  --ink:#eef2ff;--muted:#a9b4da;--red:#e34b52;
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
.note,.warn{
  margin:1rem 0;padding:.8rem .85rem;border-radius:11px;
  border:1px solid var(--line);background:rgba(255,255,255,.04);
  font-size:.95rem;overflow-wrap:anywhere;
}
.warn{border-color:#8a6a1f;background:rgba(243,200,80,.1)}
.note strong,.warn strong{color:#fff}
.quote{margin:.6rem 0;font-weight:600;color:var(--gold);overflow-wrap:anywhere}
.field{display:block;margin:0 0 1.15rem}
.lab{display:block;margin-bottom:.35rem;font-size:.9rem;color:var(--muted)}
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
.btn-ghost{background:transparent;border-color:var(--line);color:var(--muted)}
/* The remove control sits next to the wish it belongs to, so it is the one
   button that is not full-width -- and it carries its own countdown on a
   second line, so the action and the time it stays available are a single tap
   target. 44px minimum height even with the small type: it is a destructive
   action, and a cramped one invites the wrong tap. */
.btn-rm{
  display:inline-flex;flex-direction:column;align-items:flex-start;
  justify-content:center;gap:.05rem;
  width:auto;min-height:44px;margin:0;padding:.25rem .6rem;
  font-size:.82rem;line-height:1.2;text-align:left;
}
.rm-do{font-weight:600}
/* Muted and smaller, so the line reads as a note on the button rather than a
   second thing to press. */
.rm-left{font-size:.7rem;font-weight:400;color:var(--muted);white-space:nowrap}
li .rm{display:inline-block;margin:0 0 0 .4rem;vertical-align:middle}
/* The santa's "not settled yet" note, and the owner's end state. Both quiet:
   a wish fixing itself is the normal course of events, not an alarm. Same
   size and colour so the swap from one to the other does not jump. */
li .left,li .fixed{
  display:inline-block;margin-left:.4rem;
  font-size:.78rem;color:var(--muted);white-space:nowrap;
}
.foot{margin:1.1rem 0 0;text-align:center;font-size:.85rem;color:var(--muted)}
@media (prefers-reduced-motion:reduce){
  body::before{animation:none}
}
{{ decor_css }}
{{ player_css }}
@media (min-width:40em){
  body{padding:2.5rem 1.5rem max(2.5rem,env(safe-area-inset-bottom))}
  .card{padding:1.9rem}
  .garland{margin:-1.9rem -1.9rem 1.6rem}
  h1{font-size:1.85rem}
}
</style>
</head>
<body>
{{ santa }}
{{ player }}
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
    <!-- #santee is rebuilt in place by app.js, so wishes your santee adds
         later appear without a reload. Server-rendered first, so the page is
         complete and correct with JavaScript disabled. The empty-state copy
         here and in app.js must stay in step.

         A wish still inside its window is marked as not settled yet, so a
         santa does not go and buy something their santee is about to take
         back. No id reaches this half of the page and there is nothing to
         tap: the type it renders from has no id to give (see
         models.SanteeWishView). -->
    <div id="santee">
{% if not recipient.wishes %}
      <p class="muted">{{ recipient.name }} hat noch keine Wünsche angegeben.
        Neue Wünsche erscheinen hier automatisch.</p>
{% else %}
      <ol>
{% for wish in recipient.wishes %}
        <li><span>{{ wish.text }}</span>
{% if wish.removable_seconds %}
          <span class="left" data-kind="provisional"
                data-left="{{ wish.removable_seconds }}"
                >{{ provisional_label(wish.removable_seconds) }}</span>
{% endif %}
        </li>
{% endfor %}
      </ol>
{% endif %}
    </div>

    <h2>Deine Wünsche</h2>
    <!-- No edit field anywhere, because there is no route behind one: a wish's
         text can never change. A wish still inside its removal window gets a
         plain POST form -- app.js intercepts it through one delegated listener
         on #mine, so the same markup works with and without JavaScript, and
         keeps working after a poll re-renders the list. `wish.removable` is
         the server's verdict from the server clock; the button disappearing is
         a consequence of that, never the rule itself.

         The countdown lives *inside* the button, so the control and the time
         it is valid for are one tap target rather than a button with a label
         beside it that invites a near miss. Two spans, because the visible
         text is two lines -- and read straight out that is a clipped
         fragment, so the aria-label carries the whole sentence instead (see
         templates.removal_label).

         `data-left` is the server's seconds-remaining, which app.js ticks down
         once a second -- so the countdown is already right on this
         server-rendered page, and without JavaScript it simply does not move
         rather than being absent. Never a deadline for the browser to
         subtract its own clock from: see models.WishView. -->
    <div id="mine">
{% if not me.wishes %}
      <p class="muted">Noch keine Wünsche.</p>
{% else %}
      <ol>
{% for wish in me.wishes %}
        <li><span>{{ wish.text }}</span>
{% if wish.removable %}
          <form class="rm" method="post"
                action="/{{ secret|urlencode }}/wishes/{{ wish.id|urlencode }}/remove">
            <button class="btn btn-ghost btn-rm" type="submit"
                    data-kind="remove" data-left="{{ wish.removable_seconds }}"
                    aria-label="{{ removal_label(wish.removable_seconds) }}">
              <span class="rm-do">Entfernen</span>
              <span class="rm-left">{{ remaining_label(wish.removable_seconds) }}</span>
            </button>
          </form>
{% else %}
          <span class="fixed">{{ permanent_label }}</span>
{% endif %}
        </li>
{% endfor %}
      </ol>
{% endif %}
    </div>

    <div class="note">
      <strong>Du kannst jederzeit weitere Wünsche hinzufügen.</strong>
      Einen neuen Wunsch kannst du noch {{ removal_window }} lang wieder
      entfernen.
    </div>

    <!-- Plain POST, and it stays plain: without JavaScript this submits, the
         server appends and answers a 303 back to this page. app.js intercepts
         the submit event and sends the identical POST with fetch instead --
         which is what keeps the document, and therefore the music, alive. -->
    <form id="addform" method="post" action="/{{ secret|urlencode }}/wishes">
      <label class="field">
        <span class="lab">Neuer Wunsch</span>
        <input id="wish" type="text" name="wish" value=""
               maxlength="{{ max_wish_len }}" required
               autocomplete="off" autocapitalize="sentences" autocorrect="on"
               spellcheck="true" enterkeyhint="done">
      </label>
      <button id="addbtn" class="btn btn-primary" type="submit">Hinzufügen</button>
    </form>

    <!-- app.js renders any error -- from adding and from removing -- in here.
         Empty on a server-rendered page, so the no-JS path never shows an
         empty box. -->
    <div id="addui" aria-live="polite"></div>

    <!-- No controls: the music is meant to just play. It is started by app.js,
         because browsers refuse to play audio before a user gesture -- so it
         begins on the visitor's first tap if autoplay is denied. -->
    <audio id="bgm" src="/{{ secret|urlencode }}/music.wav"
           loop preload="auto"></audio>

    <div id="ss" hidden
         data-wishes-url="/{{ secret|urlencode }}/wishes"></div>
    <script src="/{{ secret|urlencode }}/app.js" defer></script>
{% endblock %}
"""
# Deliberately no `autofocus`: on a phone it pops the keyboard and scrolls the
# list of wishes already on the page out of view.
#
# Deliberately no wish *count* anywhere -- no numbered slots, no "x von y", no
# hint about MAX_WISHES. The whole point of the model is that there is no fixed
# number of wishes, and the cap is an abuse backstop nobody should ever meet;
# advertising it would re-introduce exactly the limit we removed. Same reason
# the character limit is only `maxlength` and goes unmentioned.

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
# Page script
# --------------------------------------------------------------------------

#: Served from /{secret}/app.js so the CSP can be `script-src 'self'` rather
#: than `'unsafe-inline'`. Deliberately dependency-free ES5-ish: it runs on
#: whatever phone someone opens the link with, and the page is already complete
#: without it (everything here is progressive enhancement -- the form posts and
#: the server appends, exactly as it does with this script loaded).
#:
#: It does three things: start the background music on the first user gesture,
#: poll for wishes that were added (or removed) elsewhere, and send both write
#: requests -- add a wish, remove a recent one -- with `fetch` *without
#: navigating*, because a navigation would tear down the <audio> element and
#: the music would stop.
#:
#: Removability is never decided here. The server sends a `removable` flag per
#: wish and this only renders it, so a stale page cannot grant anything: the
#: request is re-judged on arrival.
#:
#: Wish text is written with textContent, never innerHTML. That is the one rule
#: in this file that matters: it is the JS-side equivalent of the autoescaping
#: that protects the server-rendered path.
APP_JS = """(function () {
  "use strict";

  var root = document.getElementById("ss");
  if (!root) { return; }
  var wishesUrl = root.getAttribute("data-wishes-url");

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

  /* --- poll for new wishes ----------------------------------------------
     Both lists can grow at any time: the santee's because they added
     something, and our own because we added it in another tab. Nothing ever
     shrinks, so there is no removal case to render.

     Wish text goes in through textContent, never innerHTML. That is the one
     rule in this file that matters -- it is the JS-side equivalent of the
     server's autoescaping. */
  var santeeBox = document.getElementById("santee");
  var myBox = document.getElementById("mine");

  function para(text) {
    var el = document.createElement("p");
    el.className = "muted";
    el.textContent = text;
    return el;
  }

  function emptyList(box, wishes, emptyText) {
    while (box.firstChild) { box.removeChild(box.firstChild); }
    if (!wishes || !wishes.length) {
      box.appendChild(para(emptyText));
      return null;
    }
    var list = document.createElement("ol");
    box.appendChild(list);
    return list;
  }

  /* The santee's list: text, plus how long the wish might still change. No
     ids reach this side and no control is rendered here -- it is not our list
     to change, and the JSON it comes from has no id to render anyway. */
  function renderList(box, wishes, emptyText) {
    var list = emptyList(box, wishes, emptyText);
    if (!list) { return; }
    for (var i = 0; i < wishes.length; i++) {
      var wish = wishes[i];
      var item = document.createElement("li");
      var text = document.createElement("span");
      text.textContent = wish.text;
      item.appendChild(text);
      var left = wish.removable_seconds;
      if (left > 0) {
        var note = marker("left", provisionalLabel(left));
        note.setAttribute("data-kind", "provisional");
        note.setAttribute("data-left", String(left));
        item.appendChild(note);
      }
      list.appendChild(item);
    }
  }

  /* --- the removal countdown --------------------------------------------
     The server sends seconds *remaining* and this ticks them down locally.
     Never a deadline: subtracting a server timestamp from the phone's own
     clock would show nonsense on a phone whose clock is wrong, and could
     offer a remove button for a wish the server is about to refuse. Every
     poll re-synchronises, so local drift is bounded by the poll interval --
     and it stays a hint either way, because the server re-judges every
     removal on arrival.

     The three shapes below must word a duration exactly as
     templates.remaining_label does; a test checks them against each other. */
  function remainingLabel(seconds) {
    var total = seconds > 0 ? Math.floor(seconds) : 0;
    if (total >= 3600) {
      var hours = Math.floor(total / 3600);
      var minutes = Math.floor((total % 3600) / 60);
      if (minutes) {
        return "noch " + hours + " Std. " + minutes + " Min.";
      }
      return "noch " + hours + " Std.";
    }
    if (total >= 60) {
      return "noch " + Math.floor(total / 60) + " Min.";
    }
    return "noch " + total + " Sek.";
  }

  /* The two sentences the seconds are worded into, mirroring
     templates.removal_label and templates.provisional_label. The owner is
     told they can still take the wish back; the santa is told it might still
     change. A test checks both against the server's wording. */
  function removalLabel(seconds) {
    return "Wunsch entfernen – " + remainingLabel(seconds) + " möglich";
  }

  function provisionalLabel(seconds) {
    return remainingLabel(seconds) + " änderbar";
  }

  function marker(className, text) {
    var el = document.createElement("span");
    el.className = className;
    el.textContent = text;
    return el;
  }

  function permanentMarker() {
    return marker("fixed", "bleibt stehen");
  }

  /* Our own list: same markup the server renders, including the remove form,
     so the delegated submit listener below works on both and a poll cannot
     turn a working button into a dead one. `removable` is the server's
     verdict, re-decided on every poll, so the control vanishes by itself once
     the window closes. */
  function renderOwnList(box, wishes, emptyText) {
    var list = emptyList(box, wishes, emptyText);
    if (!list) { return; }
    for (var i = 0; i < wishes.length; i++) {
      var wish = wishes[i];
      var item = document.createElement("li");
      var text = document.createElement("span");
      text.textContent = wish.text;
      item.appendChild(text);
      if (wish.removable) {
        var form = document.createElement("form");
        form.className = "rm";
        form.method = "post";
        /* Same URL the server puts in the action, built from the one the page
           already polls: /{secret}/wishes + /{id}/remove. */
        form.action = wishesUrl + "/" + encodeURIComponent(wish.id) + "/remove";
        /* One tap target: the action and its countdown are two spans inside
           the same button, never a button with a label next to it. data-left
           sits on the button so the ticker can count it down; every poll
           writes a fresh one over it. */
        var left = wish.removable_seconds > 0 ? wish.removable_seconds : 0;
        var btn = document.createElement("button");
        btn.type = "submit";
        btn.className = "btn btn-ghost btn-rm";
        btn.setAttribute("data-kind", "remove");
        btn.setAttribute("data-left", String(left));
        btn.setAttribute("aria-label", removalLabel(left));
        btn.appendChild(marker("rm-do", "Entfernen"));
        btn.appendChild(marker("rm-left", remainingLabel(left)));
        form.appendChild(btn);
        item.appendChild(form);
      } else {
        item.appendChild(permanentMarker());
      }
      list.appendChild(item);
    }
  }

  function poll() {
    fetch(wishesUrl, { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) {
        if (!data) { return; }
        /* These two strings must match the server-rendered empty states in
           PAGE_SANTA, or the page would change wording on the first poll. */
        if (santeeBox) {
          renderList(
            santeeBox,
            data.recipient.wishes,
            data.recipient.name +
              " hat noch keine W\u00fcnsche angegeben." +
              " Neue W\u00fcnsche erscheinen hier automatisch."
          );
        }
        if (myBox) {
          renderOwnList(
            myBox,
            data.me.wishes,
            "Noch keine W\u00fcnsche."
          );
        }
      })
      .catch(function () {});
  }

  /* --- adding a wish, without leaving the page --------------------------
     A plain form submit navigates: POST, 303, fresh document. That destroys
     the <audio> element above, and the new document has had no user gesture,
     so the browser refuses to start the music again -- the music stops every
     time you add a wish. Posting with fetch keeps this document, and with it
     the audio element, alive.

     The <form> itself is untouched and still works on its own when this
     script does not run: the server appends and answers a 303 back to this
     page. `connect-src 'self'` already allows this fetch; the request goes to
     the same origin the form posts to. */
  var form = document.getElementById("addform");
  var input = document.getElementById("wish");
  var addBtn = document.getElementById("addbtn");
  var addUi = document.getElementById("addui");

  /* Kept in step with ERROR_COPY in api.py: same situations, same wording.
     Wrong wording here would be a worse bug than no wording, because this is
     the only feedback the fetch path gives. */
  var MESSAGES = {
    0: "Das hat nicht geklappt. Versuch es in einem Moment nochmal.",
    403: "Dieser Wunsch ist schon zu lange auf der Liste und bleibt stehen.",
    404: "Diesen Wunsch gibt es nicht mehr.",
    409: "Deine Wunschliste ist voll. Da passt kein weiterer Wunsch mehr drauf.",
    413: "Zu viel Text. Schreib deinen Wunsch etwas kürzer.",
    422: "Schreib einen Wunsch in das Feld – und halt ihn kurz."
  };

  function clearUi() {
    while (addUi.firstChild) { addUi.removeChild(addUi.firstChild); }
  }

  function showError(status) {
    clearUi();
    var box = document.createElement("div");
    box.className = "warn";
    box.textContent = MESSAGES[status] || MESSAGES[0];
    addUi.appendChild(box);
  }

  /* A visible subset of the server's clean_wish, used only to decide whether
     the field is effectively blank. The server stays authoritative -- after
     the add, the list is re-rendered from it, not from this text. */
  function shorten(text) {
    return text.replace(/\\s+/g, " ").replace(/^ /, "").replace(/ $/, "");
  }

  /* One POST helper for both writes: adding a wish and removing one. Same
     no-navigation rule, same redirect handling, same failure contract -- so
     the two paths cannot drift apart. */
  function post(url, body, done) {
    fetch(url, {
      method: "POST",
      cache: "no-store",
      /* manual: do not follow the 303. Following it would download the whole
         page again just to throw it away -- we re-render from the JSON
         endpoint instead. An unfollowed redirect arrives opaque, status 0. */
      redirect: "manual",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: body
    }).then(function (response) {
      /* Anything that is not an error status counts as added. An unfollowed
         redirect arrives opaque, with status 0, so testing for failure rather
         than enumerating successes is the robust way round. */
      if (response.status >= 400) {
        done(false, response.status);
      } else {
        done(true, 0);
      }
    }).catch(function () { done(false, 0); });
  }

  if (form && input && addUi) {
    form.addEventListener("submit", function (event) {
      /* preventDefault, always: letting the form navigate would tear down the
         <audio> element and the music would stop. */
      event.preventDefault();
      if (!shorten(input.value)) {
        /* The input is `required`, so browsers normally block this first --
           but never rely on that for the only check. */
        showError(422);
        input.focus();
        return;
      }
      clearUi();
      if (addBtn) { addBtn.disabled = true; }
      post(form.getAttribute("action"), "wish=" + encodeURIComponent(input.value),
        function (ok, status) {
          /* Always hand the button back: a failed attempt must be retryable. */
          if (addBtn) { addBtn.disabled = false; }
          if (!ok) {
            showError(status);
            return;
          }
          clearUi();
          input.value = "";
          /* Re-render through the same helper the poll uses, from the same
             endpoint, so the fetch path and the poll path cannot drift apart. */
          poll();
        });
    });
  }

  /* Removing a wish, also without leaving the page. One delegated listener on
     #mine rather than a listener per button: the list is rebuilt on every
     poll, and per-button listeners would be lost with the nodes they were
     attached to (leaving buttons that navigate, which stops the music).

     The form's own action is the URL, so nothing here parses an id out of
     anything -- and the markup is identical whether the server or
     renderOwnList built it. */
  if (myBox && addUi) {
    myBox.addEventListener("submit", function (event) {
      var rm = event.target;
      if (!rm || rm.tagName !== "FORM") { return; }
      event.preventDefault();
      var btn = rm.querySelector("button");
      if (btn) { btn.disabled = true; }
      clearUi();
      post(rm.getAttribute("action"), "", function (ok, status) {
        if (btn) { btn.disabled = false; }
        if (!ok) { showError(status); }
        /* Poll either way. On success the wish is gone; on a 403 or 404 this
           page was out of date, and the re-render is what makes the stale
           button disappear instead of staying there to be tapped again. */
        poll();
      });
    });
  }

  /* Tick every second, so the countdown does not jump in 20-second steps --
     the last minute before a wish fixes itself is exactly when somebody is
     watching it. Purely cosmetic: when one reaches zero the control is
     swapped for the permanent marker straight away *and* a poll is kicked
     off, so the server has the last word on what the list really looks
     like. */
  /* Our own list: the whole control goes, replaced by the quiet marker. */
  function fixOwn(button) {
    var form = button.parentNode;
    var item = form ? form.parentNode : null;
    if (!item) { return; }
    item.removeChild(form);
    item.appendChild(permanentMarker());
  }

  /* The santee's list: the note just goes. Their santa has no control to
     remove and no business being told the wish is now permanent -- from that
     side it is simply settled. */
  function fixSantee(note) {
    if (note.parentNode) { note.parentNode.removeChild(note); }
  }

  function tick() {
    /* A static NodeList, so removing nodes inside the loop is safe. These are
       the only data-left nodes on the page, on either list. */
    var nodes = document.querySelectorAll("[data-left]");
    var anyFixed = false;
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var own = node.getAttribute("data-kind") === "remove";
      var left = parseInt(node.getAttribute("data-left"), 10);
      if (!(left > 0)) { left = 0; }
      left = left - 1;
      if (left <= 0) {
        if (own) { fixOwn(node); } else { fixSantee(node); }
        anyFixed = true;
        continue;
      }
      node.setAttribute("data-left", String(left));
      if (own) {
        /* The button's own text is in a child span; replacing the button's
           textContent would throw the action label away. */
        var line = node.querySelector(".rm-left");
        if (line) { line.textContent = remainingLabel(left); }
        node.setAttribute("aria-label", removalLabel(left));
      } else {
        node.textContent = provisionalLabel(left);
      }
    }
    if (anyFixed) { poll(); }
  }

  setInterval(tick, 1000);
  setInterval(poll, 20000);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) { poll(); }
  });
})();
"""


# --------------------------------------------------------------------------
# Environment
# --------------------------------------------------------------------------

ENV = jinja2.Environment(
    loader=jinja2.DictLoader(
        {
            "layout.html": LAYOUT,
            "santa.html": PAGE_SANTA,
            "error.html": PAGE_ERROR,
        }
    ),
    # NON-NEGOTIABLE: wish text is user input.
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)
# MAX_WISHES is deliberately *not* exposed to the templates: no page may
# mention how many wishes are possible. Only the input's silent maxlength is.
ENV.globals["max_wish_len"] = MAX_WISH_LEN
# The removal window, on the other hand, is worth saying out loud: a wish that
# silently stops being removable is worse than one you were told about.
ENV.globals["removal_window"] = REMOVAL_WINDOW_LABEL
ENV.globals["remaining_label"] = remaining_label
ENV.globals["removal_label"] = removal_label
ENV.globals["provisional_label"] = provisional_label
ENV.globals["permanent_label"] = PERMANENT_LABEL


def _chrome() -> dict[str, object]:
    """The decoration every page shares, in one place.

    All of it is self-authored markup and CSS -- never user input -- so it is
    wrapped in ``Markup`` to pass through autoescaping intact. That is the only
    reason an escape is skipped anywhere in this module, and it must stay
    limited to strings this repository wrote.
    """
    return {
        "santa": decor.santa_markup(),
        "decor_css": decor.CSS,
        # The music controls. Shipped with `hidden`, which player.JS removes:
        # without JavaScript they could not work, and a dead button is worse
        # than no button.
        "player": Markup(player.MARKUP),
        "player_css": player.CSS,
    }


def render_participant(
    *,
    secret: str,
    me: OwnWishlistView,
    recipient: WishlistView,
    card_url: str = "",
) -> str:
    """The page behind ``GET /{secret}``.

    No draft parameter and no submitted branch: the form is a single empty
    input that is always there, and ``POST`` answers with a redirect back here
    rather than re-rendering, so there is nothing to carry over.

    ``me`` and ``recipient`` are deliberately different types. Only the own
    list carries ids and a ``removable`` flag, so no amount of template editing
    can put a remove button on somebody else's wishes.
    """
    return ENV.get_template("santa.html").render(
        card_url=card_url,
        **_chrome(),
        secret=secret,
        me=me,
        recipient=recipient,
    )


def render_error(*, code: int, headline: str, detail: str) -> str:
    """Themed error page. ``detail`` must never reveal whether a secret exists."""
    return ENV.get_template("error.html").render(
        **_chrome(),
        code=code,
        headline=headline,
        detail=detail,
    )
