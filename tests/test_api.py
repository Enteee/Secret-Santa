"""Integration tests for secretsanta.api through fastapi.testclient.

The app is built with ``create_app(store)`` so the round is injected rather
than read from a module global or argv -- that dependency injection is what
makes these tests possible at all.
"""

import pytest
from fastapi.testclient import TestClient

from secretsanta.api import create_app
from secretsanta.models import MAX_WISH_LEN
from secretsanta.state import Store

from .conftest import NAMES3, snapshot, walk_cycle

# 15 base62 characters: well-formed, but not a secret in any store here.
UNKNOWN_SECRET = "zzzzzzzzzzzzzzz"


@pytest.fixture
def client(store):
    # follow_redirects=False so the 303-after-POST contract is observable.
    return TestClient(create_app(store), follow_redirects=False)


@pytest.fixture
def client4(store4):
    return TestClient(create_app(store4), follow_redirects=False)


def post(client, secret, wishes=(), action="preview"):
    """POST the wish form the way a browser would.

    ``data`` must be a dict: httpx treats any other type as a raw body, which
    then goes out chunked with no Content-Length and the app's body-size guard
    answers 411 before the form is ever parsed. A dict whose value is a list
    becomes repeated fields, which is exactly what the three wish inputs send.
    """
    data = {}
    if wishes:
        data["wishes"] = list(wishes)
    if action is not None:
        data["action"] = action
    return client.post(f"/{secret}/wishes", data=data)


def santa_of(store, recipient):
    """The participant who gives to ``recipient``."""
    return next(p for p in store.participants if p.recipient == recipient.key)


# -- the participant page --------------------------------------------------


def test_participant_page_names_both_people(client, store):
    me = store.participants[0]
    recipient = store.recipient_of(me)
    response = client.get(f"/{me.secret}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert me.name in response.text
    assert recipient.name in response.text


def test_page_title_never_leaks_the_recipient(client, store):
    me = store.participants[0]
    recipient = store.recipient_of(me)
    response = client.get(f"/{me.secret}")
    title = response.text.split("<title>", 1)[1].split("</title>", 1)[0]
    assert recipient.name not in title, "titles show up in history and tab previews"


def test_page_does_not_leak_other_secrets(client, store):
    me = store.participants[0]
    response = client.get(f"/{me.secret}")
    for other in store.participants:
        if other is not me:
            assert other.secret not in response.text


def test_the_three_recipient_states_render_distinguishably(client4, store4):
    """not-yet-submitted vs submitted-with-no-wishes vs submitted-with-wishes.

    Walk the cycle so the four participants used here are distinct: ``a`` gives
    to ``b`` and ``c`` gives to ``d``, so submitting as ``b`` and ``d`` changes
    only what ``a`` and ``c`` see, never their own halves of the page.
    """
    a, b, c, d = walk_cycle(store4)

    a_not_submitted = client4.get(f"/{a.secret}").text
    c_not_submitted = client4.get(f"/{c.secret}").text
    assert "Wollsocken" not in a_not_submitted
    assert f"{b.name} hat noch nichts abgeschickt" in a_not_submitted
    assert f"{d.name} hat noch nichts abgeschickt" in c_not_submitted

    assert post(client4, b.secret, ["Wollsocken"], "submit").status_code == 303
    assert post(client4, d.secret, [], "submit").status_code == 303

    a_with_wishes = client4.get(f"/{a.secret}").text
    c_with_nothing = client4.get(f"/{c.secret}").text

    assert "Wollsocken" in a_with_wishes
    assert "Wollsocken" not in c_with_nothing
    assert f"{d.name} hat keine Wünsche angegeben" in c_with_nothing
    assert "hat noch nichts abgeschickt" not in a_with_wishes
    assert "hat noch nichts abgeschickt" not in c_with_nothing

    # All three states must look different, not merely be stored differently.
    assert len({a_not_submitted, a_with_wishes, c_with_nothing}) == 3


def test_own_locked_list_is_shown_after_submitting(client, store):
    me = store.participants[0]
    assert post(client, me.secret, ["Wollsocken"], "submit").status_code == 303
    page = client.get(f"/{me.secret}").text
    assert "Wollsocken" in page
    assert 'name="wishes"' not in page, "a locked list must not offer an input again"


# -- the root route --------------------------------------------------------


def test_root_redirects_to_docs_and_leaks_no_roster(client, store):
    response = client.get("/")
    assert response.status_code in (301, 302, 303, 307, 308)
    assert response.headers["location"].endswith("/docs")
    for p in store.participants:
        assert p.name not in response.text
        assert p.secret not in response.text


# -- bad secrets must do nothing ------------------------------------------


def test_unknown_secret_is_a_themed_404(client):
    response = client.get(f"/{UNKNOWN_SECRET}")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")


def test_post_with_an_unknown_secret_changes_nothing(client, store):
    before = snapshot(store)
    response = post(client, UNKNOWN_SECRET, ["Wollsocken"], "submit")
    assert response.status_code == 404
    assert snapshot(store) == before, "no path may mutate before the secret is valid"


@pytest.mark.parametrize(
    "bad",
    ["!", "!!!", "x", "a b", "a" * 300, "ü", "%41", "-" * 15, "0", "~"],
    ids=lambda s: repr(s)[:16],
)
def test_malformed_secret_is_indistinguishable_from_unknown(client, bad):
    """A path-param pattern or min_length would make malformed secrets return a
    detailed Pydantic 422 while unknown ones return 404 -- an observable
    difference an attacker can use to learn the secret format."""
    reference = client.get(f"/{UNKNOWN_SECRET}")
    response = client.get(f"/{bad}")
    assert response.status_code == reference.status_code
    assert (
        response.headers["content-type"].split(";")[0]
        == reference.headers["content-type"].split(";")[0]
    )


@pytest.mark.parametrize("bad", ["!", "x", "a" * 300, "-" * 15])
def test_malformed_secret_post_is_indistinguishable_and_inert(client, store, bad):
    before = snapshot(store)
    reference = post(client, UNKNOWN_SECRET, ["Wollsocken"], "submit")
    response = post(client, bad, ["Wollsocken"], "submit")
    assert response.status_code == reference.status_code == 404
    assert (
        response.headers["content-type"].split(";")[0]
        == reference.headers["content-type"].split(";")[0]
    )
    assert snapshot(store) == before


# -- preview, submit, lock -------------------------------------------------


def test_preview_renders_a_confirmation_and_does_not_mutate(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ["Wollsocken", "", ""], "preview")
    assert response.status_code == 200
    assert "Wollsocken" in response.text
    assert "Endgültig abschicken" in response.text
    assert me.submitted is False
    assert me.wishes == []


def test_preview_of_zero_wishes_warns_before_locking(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ["", "", ""], "preview")
    assert response.status_code == 200
    assert "keine Wünsche" in response.text
    assert me.submitted is False


def test_edit_returns_to_the_form_with_the_draft(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ["Wollsocken"], "edit")
    assert response.status_code == 200
    assert 'name="wishes"' in response.text
    assert "Wollsocken" in response.text
    assert me.submitted is False


def test_submit_redirects_with_303_to_the_participant_page(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ["Wollsocken"], "submit")
    assert response.status_code == 303, "303 keeps back/refresh from re-posting"
    assert response.headers["location"] == f"/{me.secret}"
    assert me.submitted is True
    assert me.wishes == ["Wollsocken"]


def test_second_submit_conflicts_and_keeps_the_stored_wishes(client, store):
    me = store.participants[0]
    assert post(client, me.secret, ["Wollsocken"], "submit").status_code == 303
    response = post(client, me.secret, ["Fahrrad", "Buch"], "submit")
    assert response.status_code == 409
    assert me.wishes == ["Wollsocken"]
    assert me.submitted is True


def test_submit_with_no_wish_fields_at_all_locks_with_an_empty_list(client, store):
    """Zero wishes is an explicitly valid submission, and it must still lock."""
    me = store.participants[0]
    response = client.post(f"/{me.secret}/wishes", data={"action": "submit"})
    assert response.status_code == 303
    assert me.submitted is True
    assert me.wishes == []
    assert post(client, me.secret, ["too late"], "submit").status_code == 409


def test_submit_of_three_empty_fields_locks_with_an_empty_list(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ["", "", ""], "submit")
    assert response.status_code == 303
    assert me.submitted is True
    assert me.wishes == []


def test_four_non_empty_wishes_are_rejected_and_nothing_is_stored(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ["a", "b", "c", "d"], "submit")
    assert 400 <= response.status_code < 500
    assert me.submitted is False
    assert me.wishes == []


def test_over_long_wish_is_rejected_not_truncated(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ["x" * (MAX_WISH_LEN + 1)], "submit")
    assert 400 <= response.status_code < 500
    assert me.submitted is False
    assert me.wishes == []


def test_unknown_action_is_rejected_without_mutating(client, store):
    me = store.participants[0]
    before = snapshot(store)
    response = post(client, me.secret, ["Wollsocken"], "destroy")
    assert 400 <= response.status_code < 500
    assert snapshot(store) == before


# -- XSS -------------------------------------------------------------------


def test_wish_markup_is_escaped_on_the_santas_page(client, store):
    payload = "<img src=x onerror=alert(1)>"
    victim = store.participants[0]
    santa = santa_of(store, victim)

    assert post(client, victim.secret, [payload], "submit").status_code == 303
    assert victim.wishes == [payload]

    page = client.get(f"/{santa.secret}")
    assert page.status_code == 200
    assert "<img src=x" not in page.text
    assert "onerror=alert(1)>" not in page.text
    assert "&lt;img" in page.text


def test_wish_markup_is_escaped_on_the_confirm_page(client, store):
    me = store.participants[0]
    response = post(client, me.secret, ['"><script>alert(1)</script>'], "preview")
    assert response.status_code == 200
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;" in response.text


def test_wish_markup_is_escaped_on_the_own_locked_list(client, store):
    me = store.participants[0]
    payload = "<img src=x onerror=alert(1)>"
    assert post(client, me.secret, [payload], "submit").status_code == 303
    page = client.get(f"/{me.secret}")
    assert "<img src=x" not in page.text
    assert "&lt;img" in page.text


# -- security headers ------------------------------------------------------


def test_participant_page_security_headers(client, store):
    me = store.participants[0]
    response = client.get(f"/{me.secret}")
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp, "we ship no JS, so block all of it"
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self'" in csp


def test_error_page_security_headers(client):
    response = client.get(f"/{UNKNOWN_SECRET}")
    assert "no-store" in response.headers["cache-control"]
    assert "default-src 'none'" in response.headers["content-security-policy"]


def test_docs_is_not_broken_by_the_strict_csp(client):
    """Swagger UI comes from a CDN, so default-src 'none' would blank it."""
    response = client.get("/docs")
    csp = response.headers.get("content-security-policy", "")
    assert "default-src 'none'" not in csp


def test_strict_csp_does_not_leak_off_the_participant_pages(client, store):
    """The relaxed docs policy must be the exception, not the default."""
    me = store.participants[0]
    strict = client.get(f"/{me.secret}").headers["content-security-policy"]
    assert "default-src 'none'" in strict


# -- the documented API ----------------------------------------------------


def test_openapi_lists_the_api_but_not_the_participant_pages(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/{secret}/wishes" in paths
    assert "/{secret}" not in paths, "participant pages are not an API"
    assert "/" not in paths


def test_openapi_contains_no_real_secret(client, store):
    body = client.get("/openapi.json").text
    for p in store.participants:
        assert p.secret not in body


def test_docs_loads_swagger_from_a_cdn(client):
    response = client.get("/docs")
    assert response.status_code == 200
    assert "cdn.jsdelivr.net" in response.text
    assert "/static/" not in response.text, "nothing is vendored into the closure"


def test_redoc_is_served(client):
    response = client.get("/redoc")
    assert response.status_code == 200


# -- the store really is injected -----------------------------------------


def test_each_app_serves_only_its_own_store():
    one = Store.start(NAMES3, seed=1)
    two = Store.start(NAMES3, seed=2)
    client_one = TestClient(create_app(one), follow_redirects=False)
    secret_of_two = two.participants[0].secret
    assert client_one.get(f"/{secret_of_two}").status_code == 404


# -- the "Kein Wunsch" button ----------------------------------------------


def test_kein_wunsch_button_confirms_an_empty_list(client, store):
    """The explicit opt-out goes to the confirm page, not straight to a lock."""
    me = store.participants[0]
    response = post(client, me.secret, [], "none")
    assert response.status_code == 200
    assert "keine" in response.text.lower()
    # Still nothing written: the confirm page is the irreversibility gate.
    assert me.submitted is False
    assert me.wishes == []


def test_kein_wunsch_discards_anything_typed_in_the_fields(client, store):
    """Pressing it with text in the fields must mean "no wishes", not that text.

    The browser posts the inputs regardless of which button was used, so the
    handler has to ignore them for this action.
    """
    me = store.participants[0]
    response = post(client, me.secret, ["Wollsocken", "Fahrrad"], "none")
    assert response.status_code == 200
    assert "Wollsocken" not in response.text
    assert "Fahrrad" not in response.text


def test_kein_wunsch_then_submit_locks_with_no_wishes(client, store):
    me = store.participants[0]
    post(client, me.secret, ["Wollsocken"], "none")
    response = post(client, me.secret, [], "submit")
    assert response.status_code == 303
    assert me.submitted is True
    assert me.wishes == []  # locked, and explicitly empty


def test_kein_wunsch_needs_a_valid_secret_like_everything_else(client, store):
    before = snapshot(store)
    response = client.post("/wrongsecret/wishes", data={"action": "none"})
    assert response.status_code == 404
    assert snapshot(store) == before
