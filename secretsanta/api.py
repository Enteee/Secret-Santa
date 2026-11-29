"""The HTTP surface: three routes, one authorization choke point.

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

Language rule: everything here is English except ``ERROR_COPY``, which is the
text a participant reads in the rendered error page.
"""

import logging
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import music, templates
from .models import MAX_WISHES, MAX_WISH_LEN, WishesResponse, WishSubmission
from .state import AlreadySubmitted, Participant, Store

log = logging.getLogger("secretsanta")

#: Nothing legitimate comes close: three wishes of 200 characters each is well
#: under 1 KiB. The cap exists so ``python-multipart`` is never handed a body
#: worth streaming -- it is enforced in middleware, before any parsing happens.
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
        f"Höchstens {MAX_WISHES} Wünsche, je höchstens {MAX_WISH_LEN} Zeichen.",
    ),
    404: (
        "Dieses Türchen gibt es nicht",
        "Prüf nochmal den Link, den du bekommen hast.",
    ),
    405: ("Falscher Weg", "Diese Adresse nimmt so keine Eingaben an."),
    409: (
        "Schon abgeschickt",
        "Deine Wünsche stehen fest und lassen sich nicht mehr ändern.",
    ),
    411: ("Das hat nicht geklappt", "Die Anfrage konnte nicht gelesen werden."),
    413: (
        "Zu viel Text",
        f"Höchstens {MAX_WISHES} Wünsche, je höchstens {MAX_WISH_LEN} Zeichen.",
    ),
    422: (
        "Das hat nicht geklappt",
        f"Höchstens {MAX_WISHES} Wünsche, je höchstens {MAX_WISH_LEN} Zeichen.",
    ),
    500: (
        "Beim Christbaum ist die Lichterkette ausgefallen",
        "Da ist etwas schiefgegangen. Versuch es in einem Moment nochmal.",
    ),
}

GENERIC_ERROR = ERROR_COPY[500]

#: Developer-facing equivalents for the JSON surface (/docs and friends). Kept
#: deliberately as vague as the HTML copy: an unknown secret and a malformed one
#: must not be distinguishable here either.
JSON_ERROR_DETAIL: dict[int, str] = {
    400: "Malformed request.",
    404: "Not found.",
    405: "Method not allowed.",
    409: "Wishes have already been submitted and cannot be changed.",
    411: "Content-Length is required.",
    413: f"Request too large (limit {MAX_BODY_BYTES} bytes).",
    422: (
        f"Invalid submission: at most {MAX_WISHES} wishes, "
        f"each at most {MAX_WISH_LEN} characters."
    ),
    500: "Internal server error.",
}


class WishForm(WishSubmission):
    """``WishSubmission`` plus the button that was pressed.

    ``action`` lives *in* the model rather than as a second ``Form()``
    parameter because FastAPI (0.141.1) only treats a Pydantic model as the
    flat form body when it is the **sole** body parameter; adding any second
    one makes it expect a nested ``body=`` field, and then every real
    submission fails with 422. Subclassing keeps one form-encoded,
    Pydantic-validated write path -- the wish rules stay owned by
    ``WishSubmission`` -- and documents both fields in a single OpenAPI schema.
    """

    action: Literal["preview", "none", "edit", "submit"] = "preview"


# -- the single rejection -------------------------------------------------
#
# Each of these exists exactly once, so "what does a wrong secret do?" is
# trivially auditable: it raises the same bare 404 whether it was malformed,
# unknown, or raced away between the lookup and the commit.


def _reject() -> HTTPException:
    """The one and only rejection for a secret we do not know."""
    return HTTPException(status_code=404)


def _conflict() -> HTTPException:
    """Submission is one-shot; a second attempt is a 409, not a silent no-op."""
    return HTTPException(status_code=409)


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


def create_app(store: Store) -> FastAPI:
    """Build the app around an already-started :class:`Store`."""

    app = FastAPI(
        title="Secret Santa",
        version="1.1",
        description=(
            "Every participant gets one private link, `/{secret}`, showing who "
            "they give to and what that person wishes for. Each participant may "
            "submit up to three wishes of their own, exactly once -- submission "
            "is final.\n\n"
            "The participant pages are deliberately **not** in this schema: "
            "they are not an API, and no real secret may ever appear here as an "
            "example. Only the write path is documented.\n\n"
            "The secret *is* the authorization -- there is no other login. "
            "Anyone holding the link can lock that participant's wishes in once."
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
    async def participant_page(me: CurrentParticipant, store: StoreDep) -> Response:
        recipient = store.recipient_of(me)
        return HTMLResponse(
            templates.render_participant(
                secret=me.secret,
                me=store.view(me),
                recipient=store.view(recipient),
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
            me=store.view(me),
            recipient=store.view(store.recipient_of(me)),
        )

    @app.api_route("/{secret}/app.js", methods=["GET", "HEAD"], include_in_schema=False)
    async def page_script(me: CurrentParticipant) -> Response:
        # Served from a route rather than inlined, so the CSP can be
        # `script-src 'self'` instead of `'unsafe-inline'` -- injected markup
        # then cannot execute even if escaping were somehow defeated. Behind the
        # secret like everything else, for one authorization rule, not two.
        return Response(
            content=templates.APP_JS,
            media_type="text/javascript; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    # HEAD as well as GET: media clients probe a source before fetching it,
    # and @app.get registers GET only -- unlike Flask, which auto-handled HEAD.
    @app.api_route(
        "/{secret}/music.wav", methods=["GET", "HEAD"], include_in_schema=False
    )
    async def background_music(me: CurrentParticipant) -> Response:
        # Not inlined as a data: URI, so the page stays a few kilobytes and the
        # ~80 kB of audio is only fetched when it is actually played.
        return Response(content=music.WAV_BYTES, media_type="audio/wav")

    @app.post(
        "/{secret}/wishes",
        response_class=HTMLResponse,
        summary="Preview, edit or finally submit a participant's wishes",
        description=(
            "Form-encoded (`application/x-www-form-urlencoded`). The form works without JavaScript; the page script only polls for updates. "
            "`wishes` may be repeated; empty fields are dropped, and zero wishes "
            "is a valid submission.\n\n"
            "* `action=preview` -- render the confirmation page. **No mutation.**\n"
            "* `action=none` -- same, for an explicitly empty wishlist: any "
            "submitted wishes are discarded. **No mutation.**\n"
            "* `action=edit` -- re-render the form with the submitted draft.\n"
            "* `action=submit` -- write the wishes irreversibly and answer `303` "
            "to `/{secret}`, so that the back button and pull-to-refresh do not "
            "re-submit.\n\n"
            "A second `submit` is a `409`. An unknown *or* malformed secret is an "
            "indistinguishable `404`, and never changes any state."
        ),
        responses={
            303: {"description": "Submitted; redirect to the participant's own page"},
            404: {"description": "Unknown or malformed secret (indistinguishable)"},
            409: {"description": "Wishes have already been submitted"},
            413: {"description": "Request body too large"},
            422: {
                "description": (
                    f"More than {MAX_WISHES} wishes, or a wish over "
                    f"{MAX_WISH_LEN} characters"
                )
            },
        },
    )
    async def submit_wishes(
        me: CurrentParticipant,
        store: StoreDep,
        body: Annotated[WishForm, Form()],
    ) -> Response:
        # Reaching this line already means the secret was valid: the only
        # authorization check ran in the dependency, above any mutation.
        recipient_view = store.view(store.recipient_of(me))

        if me.submitted:
            # Cheap early out. The authoritative check is inside store.submit,
            # under the lock, because two people tapping submit in the same
            # party minute is the normal case.
            raise _conflict()

        if body.action in ("preview", "none"):
            # No mutation whatsoever: the confirm page is the irreversibility
            # gate, and the cleaned values round-trip through hidden fields.
            #
            # "none" is the explicit "Weiter ohne Wunsch" button: it discards whatever
            # is in the fields and confirms an empty list. It deliberately still
            # goes through the confirm page rather than locking straight away --
            # submitting is irreversible, so one stray tap must not be able to
            # commit it.
            return HTMLResponse(
                templates.render_confirm(
                    secret=me.secret,
                    recipient=recipient_view,
                    wishes=[] if body.action == "none" else body.wishes,
                )
            )

        if body.action == "edit":
            return HTMLResponse(
                templates.render_participant(
                    secret=me.secret,
                    me=store.view(me),
                    recipient=recipient_view,
                    draft=body.wishes,
                )
            )

        # action == "submit": the store owns the locking, the inside-the-lock
        # re-check and the rollback-on-OSError. Do not re-implement any of it
        # here; just translate what it raises.
        try:
            store.submit(me.secret, body.wishes)
        except AlreadySubmitted:
            raise _conflict()
        except KeyError:
            # The secret vanished between dependency and commit. Same bare 404
            # as any other unknown secret.
            raise _reject()
        except OSError:
            # The store already rolled back, so nothing claims to be locked.
            # Never show the participant why.
            log.exception("could not persist wishes for %s", me.key)
            raise HTTPException(status_code=500)

        # 303, not 200: the back button and pull-to-refresh must not re-submit.
        return RedirectResponse(url=f"/{quote(me.secret)}", status_code=303)

    return app
