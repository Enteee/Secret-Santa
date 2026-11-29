"""The HTTP surface: one read route, one write route, one authorization choke point.

Design notes that are load-bearing rather than decorative:

* ``create_app(store)`` takes its store as an argument instead of reading a
  module global. That is what makes the app importable and testable without
  touching ``sys.argv`` -- the single-file Flask predecessor called
  ``parse_args()`` at import time and therefore could not be imported at all.
* Every route keyed by ``{secret}`` resolves it through one dependency,
  ``current_participant``. An invalid secret never reaches a handler body, so
  **no code path can mutate state before the secret has been validated**.
* There is deliberately **no** ``pattern``/``min_length``/``max_length`` on the
  ``{secret}`` path parameter. A constraint there would make a malformed secret
  fail with a detailed Pydantic 422 while an unknown-but-well-formed one gets a
  bare 404 -- an observable difference that leaks which secrets are even
  plausible. Validation lives only inside the dependency, so both produce the
  identical response from the same one-line helper.
* No ``secrets.compare_digest`` and no rate limiter: a secret is 15 base62
  characters (~89 bits), so guessing is not a threat a constant-time compare or
  a token bucket would improve. Timing a Python dict lookup cannot recover 89
  bits of entropy.
* No CSRF token: the secret *is* the capability. Anyone able to forge the POST
  already knows the secret and could POST directly, so a token would add
  machinery and zero security. ``Referrer-Policy: no-referrer`` covers the one
  real leak path, since the secret sits in the URL.
* **There is still no DELETE and no PUT.** A wish is removed by
  ``POST /{secret}/wishes/{wish_id}/remove``, because an HTML form can only
  ever send GET or POST and the no-JavaScript path has to keep working. Any
  other method on either wishes path is a 405 from the router itself.
* A wish is addressed by **id**, never by list position. Removal shifts the
  list, and the page re-renders itself from a poll every 20 seconds, so an
  index that was right when the page rendered could well name a different wish
  by the time the request arrives -- it would delete the wrong one.
* Nothing about *time* is taken from the request. Whether a wish is still
  inside its removal window is decided by the store, from the server clock,
  inside the lock. The ``removable`` flag the page renders is a hint; it is
  never an input.
* Each mutation is **one** request: a form-encoded ``wish`` field in, a ``303``
  back to the page out; or a POST to one wish's remove path, same ``303``. The
  page's JavaScript sends the very same requests with ``fetch`` so the document
  (and with it the background music) survives, so each write has exactly one
  path whether or not the script runs.

Language rule: everything here is English except ``ERROR_COPY``, which is the
text a participant reads in the rendered error page.
"""

import logging
import re
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import card, decor, music, player, templates
from .models import (
    MAX_WISHES,
    MAX_WISH_LEN,
    REMOVAL_WINDOW,
    WishesResponse,
    WishSubmission,
)
from .state import (
    Participant,
    Store,
    WishLimitReached,
    WishNotFound,
    WishNotRemovable,
)

log = logging.getLogger("secretsanta")

#: Nothing legitimate comes close: one wish of at most 100 characters is a body
#: of well under 200 bytes. The cap exists so ``python-multipart`` is never
#: handed a body worth streaming -- it is enforced in middleware, before any
#: parsing happens.
MAX_BODY_BYTES = 16 * 1024

#: FastAPI's own routes, which pull Swagger UI / ReDoc from a CDN. They are the
#: only paths that get the relaxed CSP.
DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})

#: Participant pages now carry one script (polling for new wishes) and play
#: audio, so ``default-src 'none'`` can no longer stand alone. It is still a
#: tight policy: ``script-src 'self'`` with no ``'unsafe-inline'`` and no
#: ``'unsafe-eval'`` means injected markup cannot execute -- only the script
#: served from our own route can -- and the script touches the DOM through
#: textContent only. ``connect-src 'self'`` keeps the polling on this origin,
#: and nothing may be loaded from anywhere else.
CSP_STRICT = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "script-src 'self'; connect-src 'self'; media-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)

#: Swagger UI and ReDoc are CDN-hosted (deliberately: this app ships no static
#: assets), so the strict policy would blank them out. This relaxed policy must
#: never leak onto a participant page -- hence the exact-path scoping below.
CSP_DOCS = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net "
    "https://fonts.googleapis.com; "
    "font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly; "
    "worker-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'"
)

#: The only German in this module: this is page content, read by a participant
#: in a browser. Never an exception message -- a participant must not learn
#: anything about internals, and the operator gets the detail from ``log``.
ERROR_COPY: dict[int, tuple[str, str]] = {
    400: (
        "Das hat nicht geklappt",
        "Die Anfrage konnte nicht gelesen werden.",
    ),
    403: (
        "Dieser Wunsch bleibt jetzt stehen",
        "Er ist schon zu lange auf der Liste, um noch entfernt zu werden.",
    ),
    404: (
        "Dieses Türchen gibt es nicht",
        "Prüf nochmal den Link, den du bekommen hast.",
    ),
    405: ("Falscher Weg", "Diese Adresse nimmt so keine Eingaben an."),
    409: (
        "Deine Wunschliste ist voll",
        "Da passt kein weiterer Wunsch mehr drauf.",
    ),
    411: ("Das hat nicht geklappt", "Die Anfrage konnte nicht gelesen werden."),
    413: ("Zu viel Text", "Schreib deinen Wunsch etwas kürzer."),
    422: (
        "Das hat nicht geklappt",
        "Schreib einen Wunsch in das Feld – und halt ihn kurz.",
    ),
    500: (
        "Beim Christbaum ist die Lichterkette ausgefallen",
        "Da ist etwas schiefgegangen. Versuch es in einem Moment nochmal.",
    ),
}
# Deliberately numberless. 409 is the only copy here that refers to the wish
# cap at all, and it is only ever rendered to somebody who already hit it --
# the participant page itself never mentions a count or a character limit, and
# neither does any error they can reach by using the page normally.

GENERIC_ERROR = ERROR_COPY[500]

#: Developer-facing equivalents for the JSON surface (/docs and friends). Kept
#: deliberately as vague as the HTML copy: an unknown secret and a malformed one
#: must not be distinguishable here either.
JSON_ERROR_DETAIL: dict[int, str] = {
    400: "Malformed request.",
    403: (
        "Past its removal window: a wish may only be removed within "
        f"{int(REMOVAL_WINDOW.total_seconds() // 3600)} hours of being added."
    ),
    404: "Not found.",
    405: "Method not allowed.",
    409: f"Wish limit reached (at most {MAX_WISHES} wishes).",
    411: "Content-Length is required.",
    413: f"Request too large (limit {MAX_BODY_BYTES} bytes).",
    422: ("Invalid wish: must not be empty and at most " f"{MAX_WISH_LEN} characters."),
    500: "Internal server error.",
}


# -- the single rejection -------------------------------------------------
#
# Each of these exists exactly once, so "what does a wrong secret do?" is
# trivially auditable: it raises the same bare 404 whether it was malformed,
# unknown, or raced away between the lookup and the commit.


def _reject() -> HTTPException:
    """The one and only rejection for a secret we do not know."""
    return HTTPException(status_code=404)


def _limit_reached() -> HTTPException:
    """At ``MAX_WISHES``: a refusal, not a silent no-op that loses the wish."""
    return HTTPException(status_code=409)


def _too_late() -> HTTPException:
    """Past the removal window.

    403, not 409: 409 already means "your wishlist is full" to this app, and
    one status code with two unrelated error pages behind it is how a
    participant ends up reading the wrong explanation. 403 is also the honest
    reading -- the request is well-formed and the wish exists, the caller is
    simply no longer allowed to remove it.
    """
    return HTTPException(status_code=403)


def _security_headers(path: str) -> dict[str, str]:
    return {
        # The santee's wishes must not sit in a borrowed phone's cache, and the
        # URL itself is a credential, so nothing here is cacheable.
        "Cache-Control": "no-store",
        # The secret is in the URL path: never hand it to another origin.
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": CSP_DOCS if path in DOCS_PATHS else CSP_STRICT,
    }


def _error_response(code: int) -> HTMLResponse:
    """A themed HTML error page, with the security headers already on it.

    The headers are set here as well as in the middleware because Starlette's
    ``ServerErrorMiddleware`` sits *outside* the user middleware stack: a 500
    produced by the catch-all handler would otherwise escape bare-headed.
    """
    headline, detail = ERROR_COPY.get(code, GENERIC_ERROR)
    return HTMLResponse(
        content=templates.render_error(code=code, headline=headline, detail=detail),
        status_code=code,
        # Not a docs path by construction -- error pages are participant-facing,
        # so they get the strict policy.
        headers=_security_headers("/"),
    )


def _ranged(data: bytes, request: Request, media_type: str) -> Response:
    """Serve bytes with HTTP range support.

    Not optional for audio: iOS Safari probes a media source with
    ``Range: bytes=0-1`` before it will play anything, and if the server
    answers ``200`` with the whole body instead of ``206`` it gives up and the
    element stays silent. That is why the music worked on desktop and not on a
    phone. Advertising ``Accept-Ranges`` also lets any client seek without
    re-downloading two megabytes.
    """
    total = len(data)
    header = request.headers.get("range")
    if not header:
        return Response(
            content=data, media_type=media_type, headers={"Accept-Ranges": "bytes"}
        )

    unsatisfiable = Response(
        status_code=416,
        headers={"Accept-Ranges": "bytes", "Content-Range": f"bytes */{total}"},
    )
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if match is None:
        return unsatisfiable
    first, last = match.group(1), match.group(2)
    if first:
        start = int(first)
        end = int(last) if last else total - 1
    elif last:
        # "bytes=-N": the final N bytes.
        start, end = max(0, total - int(last)), total - 1
    else:
        return unsatisfiable
    if start >= total or start > end:
        return unsatisfiable
    end = min(end, total - 1)

    return Response(
        content=data[start : end + 1],
        status_code=206,
        media_type=media_type,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{total}",
        },
    )


def create_app(store: Store) -> FastAPI:
    """Build the app around an already-started :class:`Store`."""

    app = FastAPI(
        title="Secret Santa",
        version="2.0",
        description=(
            "Every participant gets one private link, `/{secret}`, showing who "
            "they give to and what that person wishes for. A participant may "
            "add a wish at any time, as often as they like.\n\n"
            "A wish can be taken back for "
            f"{int(REMOVAL_WINDOW.total_seconds() // 3600)} hours after it was "
            "added, and is **permanent** after that -- there is no route that "
            "edits a wish at all, and none that removes an older one. The "
            "window is measured server-side against the stored timestamp; "
            "nothing a client sends about time is consulted. A generous "
            f"server-side cap of {MAX_WISHES} wishes exists purely to stop a "
            "link holder from growing the state file without bound.\n\n"
            "The participant pages are deliberately **not** in this schema: "
            "they are not an API, and no real secret may ever appear here as an "
            "example. Only the write path is documented.\n\n"
            "The secret *is* the authorization -- there is no other login. "
            "Anyone holding the link can add wishes to that participant's list."
        ),
        # /docs, /redoc and /openapi.json stay at their defaults: CDN-backed
        # Swagger UI, no /static mount, no vendored swagger-ui-dist, nothing
        # added to the Nix closure.
    )

    def get_store() -> Store:
        return store

    def current_participant(
        secret: str,
        store: Annotated[Store, Depends(get_store)],
    ) -> Participant:
        """Resolve ``{secret}`` or reject. The *only* authorization check.

        Because this is a dependency, a wrong secret never reaches a handler
        body -- so a wrong secret provably does nothing at all. No constraint is
        declared on ``secret`` (see the module docstring) so that a malformed
        secret and an unknown one are indistinguishable.
        """
        p = store.by_secret(secret)
        if p is None:
            raise _reject()
        return p

    CurrentParticipant = Annotated[Participant, Depends(current_participant)]
    StoreDep = Annotated[Store, Depends(get_store)]

    # -- middleware -------------------------------------------------------

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Size cap first, before anything can start parsing a body.
        if request.method in ("POST", "PUT", "PATCH"):
            raw_length = request.headers.get("content-length")
            if raw_length is None:
                # A browser form always sends Content-Length; refusing a
                # chunked body is what keeps the cap from being bypassable.
                return _error_response(411)
            try:
                length = int(raw_length)
            except ValueError:
                return _error_response(400)
            if length > MAX_BODY_BYTES:
                return _error_response(413)

        response = await call_next(request)
        for name, value in _security_headers(request.url.path).items():
            response.headers[name] = value
        return response

    # -- error handling ---------------------------------------------------
    #
    # FastAPI answers HTTPException with JSON; participant pages need themed
    # HTML. Everything outside /docs is participant surface, including the
    # documented write path, which returns HTML on success too.

    def _wants_html(request: Request) -> bool:
        return request.url.path not in DOCS_PATHS

    @app.exception_handler(StarletteHTTPException)
    async def _on_http_exception(request: Request, exc: StarletteHTTPException):
        if _wants_html(request):
            return _error_response(exc.status_code)
        # JSON only on the docs surface, and still with no detail that could
        # distinguish an unknown secret from a malformed one.
        return JSONResponse(
            {"detail": JSON_ERROR_DETAIL.get(exc.status_code, JSON_ERROR_DETAIL[500])},
            status_code=exc.status_code,
            headers=_security_headers(request.url.path),
        )

    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(request: Request, exc: RequestValidationError):
        # Pydantic's detail echoes the submitted input back; log it for the
        # operator and show the participant the rule instead.
        log.info("422 on %s: %s", request.url.path, exc.errors())
        if _wants_html(request):
            return _error_response(422)
        return JSONResponse(
            {"detail": JSON_ERROR_DETAIL[422]},
            status_code=422,
            headers=_security_headers(request.url.path),
        )

    @app.exception_handler(Exception)
    async def _on_unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)
        return _error_response(500)

    # -- routes -----------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        # The predecessor answered f"Santas: {args.santas}" here, i.e. it
        # published the entire roster to anyone who hit the bare host. Now the
        # only thing at / is the public API documentation.
        return RedirectResponse(url="/docs", status_code=302)

    @app.get("/{secret}", include_in_schema=False, response_class=HTMLResponse)
    async def participant_page(
        request: Request, me: CurrentParticipant, store: StoreDep
    ) -> Response:
        recipient = store.recipient_of(me)
        return HTMLResponse(
            templates.render_participant(
                secret=me.secret,
                # own_view, not view: ids and removability exist only on one's
                # own list, so the santee's half cannot grow a remove button.
                me=store.own_view(me),
                recipient=store.view(recipient),
                # Absolute, because link-preview scrapers do not resolve
                # relative URLs. Taken from the request rather than --print_host
                # so it is right whatever name the page was actually reached by.
                card_url=str(request.url_for("preview_card", secret=me.secret)),
            )
        )

    @app.get(
        "/{secret}/wishes",
        summary="Read this participant's own entry and their santee's",
        description=(
            "What the page polls so a santee's wishes appear without a reload. "
            "Returns only what the page already displays -- never a secret or a "
            "roster key."
        ),
        responses={
            404: {"description": "Unknown secret (indistinguishable from malformed)"}
        },
    )
    async def read_wishes(me: CurrentParticipant, store: StoreDep) -> WishesResponse:
        return WishesResponse(
            me=store.own_view(me),
            recipient=store.view(store.recipient_of(me)),
        )

    @app.api_route("/{secret}/app.js", methods=["GET", "HEAD"], include_in_schema=False)
    async def page_script(me: CurrentParticipant) -> Response:
        # Served from a route rather than inlined, so the CSP can be
        # `script-src 'self'` instead of `'unsafe-inline'` -- injected markup
        # then cannot execute even if escaping were somehow defeated. Behind the
        # secret like everything else, for one authorization rule, not two.
        return Response(
            # Order matters, and only here: player.JS must run *before*
            # APP_JS. APP_JS tries to start the music immediately, and the
            # stored volume is applied by player.JS -- the other way round the
            # first moment of audio plays at full volume before the slider's
            # 30% default takes effect. decor.JS re-rolls the sleigh's flight
            # each lap; without it the CSS animation repeats one path forever.
            content=player.JS + templates.APP_JS + decor.JS,
            media_type="text/javascript; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @app.api_route(
        "/{secret}/card.png", methods=["GET", "HEAD"], include_in_schema=False
    )
    async def preview_card(me: CurrentParticipant) -> Response:
        # The link-preview image. It carries no name and no assignment -- see
        # card.py. Behind the secret like every other route, which costs
        # nothing: a scraper following the shared link already has it.
        # No Cache-Control here on purpose: the security middleware sets
        # no-store on every response, and a header set here would be
        # overwritten. Caching this would be harmless -- it is the same bytes
        # for everyone -- but not worth special-casing the middleware for.
        return Response(content=card.PNG_BYTES, media_type="image/png")

    # HEAD as well as GET: media clients probe a source before fetching it,
    # and @app.get registers GET only -- unlike Flask, which auto-handled HEAD.
    @app.api_route(
        "/{secret}/music.wav", methods=["GET", "HEAD"], include_in_schema=False
    )
    async def background_music(request: Request, me: CurrentParticipant) -> Response:
        # Not inlined as a data: URI, so the page stays a few kilobytes and the
        # audio is only fetched when it is actually played.
        return _ranged(music.WAV_BYTES, request, "audio/wav")

    @app.post(
        "/{secret}/wishes",
        response_class=HTMLResponse,
        summary="Add one wish to this participant's list",
        description=(
            "Form-encoded (`application/x-www-form-urlencoded`) with a single "
            "`wish` field. One request appends one wish and answers `303` to "
            "`/{secret}`, so the back button and pull-to-refresh do not re-post "
            "(which would duplicate it).\n\n"
            "The response carries no body worth reading: the wish's id is not "
            "returned here. The page gets it from "
            "`GET /{secret}/wishes`, which it polls anyway.\n\n"
            "Nothing reorders or edits a wish, ever; the only other write is "
            f"removing a recent one (within "
            f"{int(REMOVAL_WINDOW.total_seconds() // 3600)} hours of it being "
            "added), and any method other than `GET` or `POST` on this path is "
            "a `405`.\n\n"
            "The page's script sends exactly this request with `fetch` instead "
            "of navigating, so a browser without JavaScript submits the plain "
            "form and lands on the same one write path.\n\n"
            "An empty or whitespace-only wish is a `422`, as is one over "
            f"{MAX_WISH_LEN} characters -- it is rejected, never truncated. An "
            "unknown *or* malformed secret is an indistinguishable `404`, and "
            "never changes any state."
        ),
        responses={
            303: {"description": "Wish added; redirect to the participant's own page"},
            404: {"description": "Unknown or malformed secret (indistinguishable)"},
            409: {"description": f"Already at the cap of {MAX_WISHES} wishes"},
            413: {"description": "Request body too large"},
            422: {"description": f"Empty wish, or one over {MAX_WISH_LEN} characters"},
        },
    )
    async def add_wish(
        me: CurrentParticipant,
        store: StoreDep,
        body: Annotated[WishSubmission, Form()],
    ) -> Response:
        # Reaching this line already means the secret was valid: the only
        # authorization check ran in the dependency, above any mutation.
        #
        # No early-out and no pre-check here: the store owns the lock, the
        # inside-the-lock read of the current list and the rollback on OSError.
        # Do not re-implement any of it; just translate what it raises.
        try:
            store.add_wish(me.secret, body.wish)
        except WishLimitReached:
            raise _limit_reached()
        except KeyError:
            # The secret vanished between dependency and commit. Same bare 404
            # as any other unknown secret.
            raise _reject()
        except OSError:
            # The store already rolled back, so the page will not show a wish
            # that would be gone after a restart. Never show the participant why.
            log.exception("could not persist a wish for %s", me.key)
            raise HTTPException(status_code=500)

        # 303, not 200: the back button and pull-to-refresh must not re-post,
        # which on a grow-only list would silently duplicate the wish.
        return RedirectResponse(url=f"/{quote(me.secret)}", status_code=303)

    @app.post(
        "/{secret}/wishes/{wish_id}/remove",
        response_class=HTMLResponse,
        summary="Remove one of this participant's own recent wishes",
        description=(
            "Takes one wish back off the list and answers `303` to `/{secret}`. "
            "No body: the wish is named by `wish_id` in the path.\n\n"
            "A `POST` rather than a `DELETE` because an HTML form can only send "
            "`GET` or `POST`, and this has to work in a browser with no "
            "JavaScript. The page's script sends the same request with `fetch` "
            "so it does not navigate.\n\n"
            "Only possible for "
            f"{int(REMOVAL_WINDOW.total_seconds() // 3600)} hours after the "
            "wish was added; after that it is permanent. The window is measured "
            "**server-side**, from the stored timestamp against the server "
            "clock, and re-checked while the write lock is held -- nothing the "
            "client sends about time or removability is consulted. The edge is "
            "exclusive: at an age of exactly the window, the wish already "
            "stays.\n\n"
            "A wish restored from a state file written before timestamps "
            "existed has no recorded time and is therefore permanent.\n\n"
            "Wishes are addressed by id, never by list position: removal shifts "
            "the list, so an index could name a different wish by the time the "
            "request arrives. Everything else on the list, including every "
            "other id, is left exactly as it was, and an id is never reused."
        ),
        responses={
            303: {"description": "Wish removed; redirect to the participant's page"},
            403: {"description": "Past its removal window; nothing was changed"},
            404: {
                "description": (
                    "Unknown or malformed secret, or no wish with that id on "
                    "this list (indistinguishable, and nothing was changed)"
                )
            },
        },
    )
    async def remove_wish(
        me: CurrentParticipant,
        store: StoreDep,
        wish_id: str,
    ) -> Response:
        # Reaching this line already means the secret was valid, and the secret
        # is what scopes the list: `wish_id` is only ever looked up among *this*
        # participant's wishes, so one link can never reach another's list.
        #
        # No `pattern` on `wish_id` for the same reason the secret has none: a
        # malformed id would get a detailed 422 while an unknown one gets a bare
        # 404, and the two must look identical. The store's lookup is the only
        # check, exactly as with the secret.
        try:
            store.remove_wish(me.secret, wish_id)
        except WishNotRemovable:
            raise _too_late()
        except (WishNotFound, KeyError):
            # Unknown id, an id a concurrent request just removed, or a secret
            # that vanished between dependency and commit. Same bare 404: the
            # wish is not there, and why is not the participant's business.
            raise _reject()
        except OSError:
            # The store already rolled back, so the page will not hide a wish
            # whose removal would be undone by a restart.
            log.exception("could not persist a removal for %s", me.key)
            raise HTTPException(status_code=500)

        # 303 for the same reason as the append: a refresh must not re-post.
        # Re-posting a removal is harmless (the id is gone, so it 404s) but a
        # 404 page after a successful removal would be baffling.
        return RedirectResponse(url=f"/{quote(me.secret)}", status_code=303)

    return app
