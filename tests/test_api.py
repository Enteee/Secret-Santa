"""Integration tests for secretsanta.api through fastapi.testclient.

The app is built with ``create_app(store)`` so the round is injected rather
than read from a module global or argv -- that dependency injection is what
makes these tests possible at all.
"""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from secretsanta import decor, player, templates
from secretsanta.api import create_app
from secretsanta.models import MAX_WISHES, MAX_WISH_LEN, REMOVAL_WINDOW
from secretsanta.state import Store

from .conftest import NAMES3, NAMES4, snapshot, walk_cycle

# 15 base62 characters: well-formed, but not a secret in any store here.
UNKNOWN_SECRET = "zzzzzzzzzzzzzzz"


@pytest.fixture
def client(store):
    # follow_redirects=False so the 303-after-POST contract is observable.
    return TestClient(create_app(store), follow_redirects=False)


@pytest.fixture
def client4(store4):
    return TestClient(create_app(store4), follow_redirects=False)


class Clock:
    """A hand-wound server clock, so a wish can age without anybody sleeping."""

    def __init__(self):
        self.value = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, delta):
        self.value += delta


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def timed(clock):
    """A store the test owns the clock of, plus a client onto it."""
    store = Store.start(NAMES3, seed=42, now=clock)
    return store, TestClient(create_app(store), follow_redirects=False)


def add(client, secret, wish):
    """Append one wish: exactly what the plain form posts, in one request.

    ``data`` must be a dict: httpx treats any other type as a raw body, which
    then goes out chunked with no Content-Length and the app's body-size guard
    answers 411 before the form is ever parsed.
    """
    return client.post(f"/{secret}/wishes", data={"wish": wish})


def santa_of(store, recipient):
    """The participant who gives to ``recipient``."""
    return next(p for p in store.participants if p.recipient == recipient.key)


def script_code(text):
    """``app.js`` with its comments stripped.

    The comments explain which constructs are forbidden and therefore name
    them, so asserting on the raw text would match the prose instead of the
    code -- in both directions.
    """
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", text)


def own_section(page):
    """The participant's own half of the page: list, note and add form."""
    return page.split("<h2>Deine Wünsche</h2>", 1)[1].split('id="addui"', 1)[0]


def own_list(page):
    """Just the ``<div id="mine">`` block: the wishes themselves, no copy."""
    return page.split('<div id="mine">', 1)[1].split("</div>", 1)[0]


def santee_list(page):
    """Just the ``<div id="santee">`` block: the santee's wishes."""
    return page.split('<div id="santee">', 1)[1].split("</div>", 1)[0]


def without_urls(markup):
    """``markup`` with every ``action="..."`` removed.

    Wish ids are random base62 and appear only in those URLs, so a test about
    what *numbers the page says* has to drop them first -- an id may contain
    any digit pair, including one that looks like a limit.
    """
    return re.sub(r'action="[^"]*"', "", markup)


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


def test_the_two_recipient_states_render_distinguishably(client4, store4):
    """no-wishes-yet vs has-wishes. There is no third state any more: nothing
    is "submitted", and more wishes may arrive at any time.

    Walk the cycle so the four participants used here are distinct: ``a`` gives
    to ``b`` and ``c`` gives to ``d``, so adding a wish as ``b`` changes only
    what ``a`` sees, never ``a``'s own half of the page.
    """
    a, b, c, d = walk_cycle(store4)

    a_empty = client4.get(f"/{a.secret}").text
    c_empty = client4.get(f"/{c.secret}").text
    assert "Wollsocken" not in a_empty
    assert f"{b.name} hat noch keine Wünsche angegeben" in a_empty
    assert f"{d.name} hat noch keine Wünsche angegeben" in c_empty

    assert add(client4, b.secret, "Wollsocken").status_code == 303

    a_with_wishes = client4.get(f"/{a.secret}").text
    c_still_empty = client4.get(f"/{c.secret}").text

    assert "Wollsocken" in a_with_wishes
    assert f"{b.name} hat noch keine Wünsche angegeben" not in a_with_wishes
    assert "Wollsocken" not in c_still_empty
    assert f"{d.name} hat noch keine Wünsche angegeben" in c_still_empty
    assert a_empty != a_with_wishes


def test_the_santee_empty_state_says_more_may_still_arrive(client, store):
    """The page live-polls, so "nothing yet" must not read like "nothing, and
    that is final" the way the old submitted/not-submitted copy did."""
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    assert "Neue Wünsche erscheinen hier automatisch" in page


def test_the_page_invites_adding_more_and_explains_the_removal_window(client, store):
    """The standing copy. It has to say both halves of the rule -- removable
    for a while, permanent after -- and the figure has to come from the
    constant, not from somebody's memory of it."""
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    assert "Du kannst jederzeit weitere Wünsche hinzufügen." in page
    assert templates.REMOVAL_WINDOW_LABEL in page
    assert "entfernen" in page
    assert "Hinzufügen" in page


def test_the_removal_window_copy_is_derived_from_the_constant():
    """So the page cannot keep promising three hours after somebody changes
    the window to two."""
    assert templates.REMOVAL_WINDOW_LABEL == "3 Stunden"
    assert str(int(REMOVAL_WINDOW.total_seconds() // 3600)) in (
        templates.REMOVAL_WINDOW_LABEL
    )


def visible_text(page):
    """``page`` with its tags removed: what a reader actually reads.

    Ids, URLs and ``data-`` attributes are full of arbitrary digits, and none
    of them is the page *saying* anything.
    """
    return re.sub(r"<[^>]*>", " ", page)


def test_the_page_never_states_a_number_of_wishes(client, store):
    """ "Remove the concept of three wishes": no numbered slots, no count, and
    no advertising of the abuse cap -- the same silent treatment the character
    limit gets (it exists only as the input's ``maxlength``).

    Asserted on what the page *says*, not on which digits appear in it. A
    countdown reading "noch 20 Min." and a wish id spelled ``aa20bb`` both
    contain the cap's digits and neither is a statement about the cap; a test
    that cannot tell those apart would forbid durations and random ids.
    """
    me = store.participants[0]
    for wish in ("Wollsocken", "Fahrrad", "Buch"):
        add(client, me.secret, wish)
    page = client.get(f"/{me.secret}").text
    section = own_section(page)
    visible = visible_text(page)

    for banned in (
        f"{MAX_WISHES} Wünsche",
        f"{MAX_WISHES} Wünschen",
        f"{MAX_WISHES} Wunsch",
        f"max. {MAX_WISHES}",
        f"maximal {MAX_WISHES}",
        f"höchstens {MAX_WISHES}",
        f"bis zu {MAX_WISHES}",
        f"von {MAX_WISHES}",
        f"{MAX_WISH_LEN} Zeichen",
        f"{MAX_WISH_LEN} Buchstaben",
        "Wunsch 1",
        "Wunsch 2",
        "Wunsch 3",
        "drei Wünsche",
        "(optional)",
        "höchstens",
        "maximal",
    ):
        assert banned not in visible, f"the page must not say {banned!r}"

    # The character limit stays exactly where it was: an attribute, never copy.
    assert f'maxlength="{MAX_WISH_LEN}"' in section
    assert "Zeichen" not in visible
    assert "Wünsche" in visible, "the guard above is not passing by accident"


def test_the_form_is_a_single_always_present_input(client, store):
    """No three slots, and the form never disappears: there is no locked
    state, so a participant can always add another wish."""
    me = store.participants[0]
    before = client.get(f"/{me.secret}").text
    assert before.count('name="wish"') == 1
    assert 'name="wishes"' not in before, "the three-slot field name is gone"

    assert add(client, me.secret, "Wollsocken").status_code == 303
    after = client.get(f"/{me.secret}").text
    assert after.count('name="wish"') == 1, "the input must still be there"
    assert "Wollsocken" in after


def test_own_wishes_are_listed_in_the_order_they_were_added(client, store):
    me = store.participants[0]
    for wish in ("Wollsocken", "Fahrrad", "Buch"):
        assert add(client, me.secret, wish).status_code == 303
    page = client.get(f"/{me.secret}").text
    assert me.wish_texts == ["Wollsocken", "Fahrrad", "Buch"]
    assert page.index("Wollsocken") < page.index("Fahrrad") < page.index("Buch")


def test_the_page_offers_no_way_to_edit_a_wish(client, store):
    """A wish's text can never change, so nothing on the page is pre-filled
    with it: there is no field whose value could be edited and re-posted."""
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    page = client.get(f"/{me.secret}").text
    assert page.count('name="wish"') == 1, "only the empty new-wish input"
    assert 'value="Wollsocken"' not in page
    for banned in ("Bearbeiten", "Ändern", "Abschicken"):
        assert banned not in page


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
    response = add(client, UNKNOWN_SECRET, "Wollsocken")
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
    reference = add(client, UNKNOWN_SECRET, "Wollsocken")
    response = add(client, bad, "Wollsocken")
    assert response.status_code == reference.status_code == 404
    assert (
        response.headers["content-type"].split(";")[0]
        == reference.headers["content-type"].split(";")[0]
    )
    assert snapshot(store) == before


# -- the no-JavaScript path ------------------------------------------------


def test_a_plain_form_post_appends_in_one_step(client, store):
    """One action: type it, press the button, it is stored. No interstitial,
    and nothing but `wish` in the body."""
    me = store.participants[0]
    response = client.post(f"/{me.secret}/wishes", data={"wish": "Wollsocken"})
    assert response.status_code == 303
    assert response.headers["location"] == f"/{me.secret}"
    assert me.wish_texts == ["Wollsocken"]


def test_the_no_javascript_path_appends_every_time(client, store):
    """The whole point of keeping the server-rendered path: it still works,
    with one POST per wish and nothing to confirm."""
    me = store.participants[0]
    assert add(client, me.secret, "Wollsocken").status_code == 303
    assert me.wish_texts == ["Wollsocken"]
    assert add(client, me.secret, "Fahrrad").status_code == 303
    assert me.wish_texts == ["Wollsocken", "Fahrrad"]


# -- adding wishes ---------------------------------------------------------


def test_add_redirects_with_303_to_the_participant_page(client, store):
    me = store.participants[0]
    response = add(client, me.secret, "Wollsocken")
    assert response.status_code == 303, "303 keeps back/refresh from re-posting"
    assert response.headers["location"] == f"/{me.secret}"
    assert me.wish_texts == ["Wollsocken"]


def test_wishes_can_be_added_one_after_another_with_no_limit_in_sight(client, store):
    """The user's actual request: add a new wish at any time, as often as you
    like, with no submit step in between."""
    me = store.participants[0]
    added = []
    for i in range(10):
        wish = f"Geschenk {i}"
        assert add(client, me.secret, wish).status_code == 303
        added.append(wish)
        assert me.wish_texts == added
    assert len(me.wishes) == 10


def test_adding_the_same_wish_twice_appends_twice(client, store):
    """No dedup: the list is a history of what was added, in order."""
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    add(client, me.secret, "Wollsocken")
    assert me.wish_texts == ["Wollsocken", "Wollsocken"]


def test_a_post_can_only_ever_grow_the_list(client, store):
    """Whatever is posted, the stored list keeps every earlier entry as a
    prefix. That is append-only stated as an invariant."""
    me = store.participants[0]
    payloads = ["Wollsocken", "", "   ", "x" * (MAX_WISH_LEN + 1), "Fahrrad", "\t"]
    seen = []
    for payload in payloads:
        before = list(me.wish_texts)
        add(client, me.secret, payload)
        assert (
            me.wish_texts[: len(before)] == before
        ), "no request may shrink or rewrite"
        seen = list(me.wish_texts)
    assert seen == ["Wollsocken", "Fahrrad"]


def test_a_wish_is_cleaned_before_it_is_stored(client, store):
    me = store.participants[0]
    assert add(client, me.secret, "  Woll    socken  ").status_code == 303
    assert me.wish_texts == ["Woll socken"]


@pytest.mark.parametrize(
    "blank", ["", " ", "   ", "\t", "\r\n", "‮"], ids=lambda s: repr(s)
)
def test_a_blank_wish_is_rejected_and_appends_nothing(client, store, blank):
    me = store.participants[0]
    response = add(client, me.secret, blank)
    assert 400 <= response.status_code < 500
    assert me.wish_texts == []


def test_a_post_with_no_wish_field_at_all_is_rejected(client, store):
    me = store.participants[0]
    response = client.post(f"/{me.secret}/wishes", data={})
    assert 400 <= response.status_code < 500
    assert me.wish_texts == []


def test_over_long_wish_is_rejected_not_truncated(client, store):
    me = store.participants[0]
    response = add(client, me.secret, "x" * (MAX_WISH_LEN + 1))
    assert 400 <= response.status_code < 500
    assert me.wish_texts == []


def test_a_wish_of_exactly_the_limit_is_accepted(client, store):
    me = store.participants[0]
    wish = "x" * MAX_WISH_LEN
    assert add(client, me.secret, wish).status_code == 303
    assert me.wish_texts == [wish]


def test_the_cap_is_a_409_and_keeps_every_earlier_wish(client, store):
    """The one place the cap is allowed to surface: to somebody who hit it."""
    me = store.participants[0]
    for i in range(MAX_WISHES):
        assert add(client, me.secret, f"Geschenk {i}").status_code == 303

    response = add(client, me.secret, "einer zu viel")
    assert response.status_code == 409
    assert len(me.wishes) == MAX_WISHES
    assert me.wish_texts[0] == "Geschenk 0", "the cap must not evict the oldest wish"
    assert "einer zu viel" not in me.wish_texts


def test_the_cap_page_is_the_only_place_it_is_mentioned(client, store):
    me = store.participants[0]
    for i in range(MAX_WISHES):
        add(client, me.secret, f"Geschenk {i}")
    response = add(client, me.secret, "einer zu viel")
    assert response.status_code == 409
    assert "voll" in response.text.lower()


# -- there is no remove, and no edit --------------------------------------


@pytest.mark.parametrize("method", ["delete", "put", "patch"])
def test_no_method_other_than_post_can_touch_a_wishlist(client, store, method):
    """Append-only is enforced by the absence of a route, so the router itself
    rejects anything else before a handler could exist to get it wrong."""
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    before = snapshot(store)

    response = getattr(client, method)(f"/{me.secret}/wishes")
    assert response.status_code == 405
    assert snapshot(store) == before


@pytest.mark.parametrize("method", ["delete", "put", "patch"])
def test_no_method_other_than_get_can_touch_the_page(client, store, method):
    me = store.participants[0]
    before = snapshot(store)
    response = getattr(client, method)(f"/{me.secret}")
    assert response.status_code == 405
    assert snapshot(store) == before


def test_the_schema_documents_only_post_writes(client):
    """No DELETE and no PUT anywhere, not even for the removal: an HTML form
    cannot send either, and the no-JavaScript path has to keep working."""
    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths["/{secret}/wishes"]) == {"get", "post"}
    assert set(paths["/{secret}/wishes/{wish_id}/remove"]) == {"post"}
    for path, methods in paths.items():
        assert not {"delete", "put", "patch"} & set(methods), path


def test_posting_a_list_of_wishes_cannot_replace_the_stored_one(client, store):
    """The old three-slot field name must not be a back door: repeating
    ``wishes`` has to be ignored or rejected, never applied."""
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")

    response = client.post(f"/{me.secret}/wishes", data={"wishes": ["Fahrrad", "Buch"]})
    assert 400 <= response.status_code < 500
    assert me.wish_texts == ["Wollsocken"]


def test_an_extra_form_field_cannot_smuggle_in_a_second_change(client, store):
    """Only `wish` means anything; a leftover `wishes` field from the old
    three-slot form must not be a back door."""
    me = store.participants[0]
    response = client.post(
        f"/{me.secret}/wishes",
        data={"wish": "Wollsocken", "wishes": "Fahrrad"},
    )
    assert response.status_code == 303
    assert me.wish_texts == ["Wollsocken"], "the stray field had no effect"


# -- XSS -------------------------------------------------------------------


def test_wish_markup_is_escaped_on_the_santas_page(client, store):
    payload = "<img src=x onerror=alert(1)>"
    victim = store.participants[0]
    santa = santa_of(store, victim)

    assert add(client, victim.secret, payload).status_code == 303
    assert victim.wish_texts == [payload]

    page = client.get(f"/{santa.secret}")
    assert page.status_code == 200
    assert "<img src=x" not in page.text
    assert "onerror=alert(1)>" not in page.text
    assert "&lt;img" in page.text


def test_script_payload_is_escaped_on_the_santas_page(client, store):
    victim = store.participants[0]
    santa = santa_of(store, victim)
    assert add(client, victim.secret, '"><script>alert(1)</script>').status_code == 303

    page = client.get(f"/{santa.secret}").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page


def test_wish_markup_is_escaped_on_the_own_list(client, store):
    me = store.participants[0]
    payload = "<img src=x onerror=alert(1)>"
    assert add(client, me.secret, payload).status_code == 303
    page = client.get(f"/{me.secret}").text
    assert "<img src=x" not in page
    assert "&lt;img" in page


def test_wish_markup_is_escaped_in_the_polled_json(client, store):
    """The JSON is rendered by app.js with textContent, so it may carry the raw
    payload -- but it must not arrive pre-interpreted as HTML either."""
    me = store.participants[0]
    payload = "<img src=x onerror=alert(1)>"
    add(client, me.secret, payload)
    body = client.get(f"/{me.secret}/wishes")
    assert body.headers["content-type"].startswith("application/json")
    assert [w["text"] for w in body.json()["me"]["wishes"]] == [payload]


# -- the polling endpoint --------------------------------------------------


def test_read_wishes_returns_both_lists_and_no_secret(client, store):
    me = store.participants[0]
    recipient = store.recipient_of(me)
    add(client, me.secret, "Wollsocken")
    add(client, recipient.secret, "Fahrrad")

    body = client.get(f"/{me.secret}/wishes").json()
    assert body["me"]["name"] == me.name
    assert [w["text"] for w in body["me"]["wishes"]] == ["Wollsocken"]
    # The santee's half carries the text and how long it might still change --
    # but no id, so nothing there can be the input to a removal.
    assert body["recipient"]["name"] == recipient.name
    assert [w["text"] for w in body["recipient"]["wishes"]] == ["Fahrrad"]
    assert all("id" not in w for w in body["recipient"]["wishes"])
    raw = client.get(f"/{me.secret}/wishes").text
    for p in store.participants:
        assert p.secret not in raw
        assert p.key not in raw


def test_read_wishes_has_no_submitted_flag(client, store):
    me = store.participants[0]
    body = client.get(f"/{me.secret}/wishes").json()
    assert "submitted" not in body["me"]
    assert "submitted" not in body["recipient"]


def test_the_page_script_never_uses_inner_html(client, store):
    """The JS-side XSS guard, asserted on the served asset."""
    me = store.participants[0]
    response = client.get(f"/{me.secret}/app.js")
    assert response.status_code == 200
    script = script_code(response.text)
    assert "innerHTML" not in script
    assert "textContent" in script
    assert "data-submitted" not in script


def test_the_page_script_adds_a_wish_without_navigating(client, store):
    """A navigation tears down the <audio> element and the music stops, so the
    script must post with fetch and never reload."""
    me = store.participants[0]
    script = script_code(client.get(f"/{me.secret}/app.js").text)
    assert 'addEventListener("submit"' in script
    assert "preventDefault" in script
    assert "fetch(" in script
    assert 'method: "POST"' in script
    assert "location.reload" not in script, "a reload would stop the music"
    assert "location.href" not in script
    assert "form.submit()" not in script
    assert 'redirect: "manual"' in script, "following the 303 would refetch the page"


def test_the_page_script_surfaces_failures_inline_and_stays_retryable(client, store):
    """4xx and network failures must land in #addui, not in a dialog and not in
    silence -- and the button must come back so a retry is possible."""
    me = store.participants[0]
    script = script_code(client.get(f"/{me.secret}/app.js").text)
    assert "showError" in script
    assert "addUi.appendChild" in script
    assert "disabled = false" in script
    assert (
        "window.confirm" not in script
    ), "a browser dialog cannot be styled, tested or reliably tapped"
    assert "window.alert" not in script


def test_the_page_keeps_the_audio_element_and_the_script_that_starts_it(client, store):
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    assert f'src="/{me.secret}/music.wav"' in page
    assert f'src="/{me.secret}/app.js"' in page
    assert 'id="addui"' in page, "inline error messages need their container"


# -- security headers ------------------------------------------------------


def test_participant_page_security_headers(client, store):
    me = store.participants[0]
    response = client.get(f"/{me.secret}")
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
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


def test_openapi_describes_exactly_one_wish_field(client):
    """One field, one step: nothing else in the body means anything."""
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    form = next(v for k, v in schemas.items() if "wishsubmission" in k.lower())
    assert set(form["properties"]) == {"wish"}
    assert form["required"] == ["wish"]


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


# -- persistence across a restart, through the HTTP surface ----------------


def test_wishes_added_over_http_survive_a_restart(tmp_path):
    """The round and every wish come back, and the links keep working."""
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path)
    me = first.participants[0]
    with TestClient(create_app(first), follow_redirects=False) as c:
        for wish in ("Wollsocken", "Fahrrad"):
            assert add(c, me.secret, wish).status_code == 303

    second = Store.start(NAMES3, seed=5, path=path)
    with TestClient(create_app(second), follow_redirects=False) as c:
        page = c.get(f"/{me.secret}")
        assert page.status_code == 200, "the link handed out still works"
        assert page.text.index("Wollsocken") < page.text.index("Fahrrad")
        # And it is still a growable list, not a locked one.
        assert add(c, me.secret, "Buch").status_code == 303

    third = Store.start(NAMES3, seed=5, path=path)
    assert third.participants[0].wish_texts == ["Wollsocken", "Fahrrad", "Buch"]


# -- removing a recent wish ------------------------------------------------
#
# The window is three hours, so every test here winds the store's clock
# instead of waiting. Nothing sleeps.


def remove_url(secret, wish_id):
    return f"/{secret}/wishes/{wish_id}/remove"


def only_wish(store, p):
    """The one wish on ``p``'s list, as a record."""
    assert len(p.wishes) == 1
    return p.wishes[0]


def test_a_fresh_wish_can_be_removed_with_a_plain_post(timed):
    """The no-JavaScript path: a plain form POST, and a 303 back to the page."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)

    response = client.post(remove_url(me.secret, wish.id))
    assert response.status_code == 303
    assert response.headers["location"] == f"/{me.secret}"
    assert me.wishes == []


def test_removing_leaves_the_other_wishes_and_their_links_alone(timed):
    store, client = timed
    me = store.participants[0]
    for wish in ("Wollsocken", "Fahrrad", "Buch"):
        add(client, me.secret, wish)
    middle = me.wishes[1]
    others = [me.wishes[0].id, me.wishes[2].id]

    assert client.post(remove_url(me.secret, middle.id)).status_code == 303

    assert me.wish_texts == ["Wollsocken", "Buch"]
    assert [w.id for w in me.wishes] == others, "no id was reassigned"
    page = client.get(f"/{me.secret}").text
    assert middle.id not in page
    for wish_id in others:
        assert remove_url(me.secret, wish_id) in page


def test_a_wish_past_the_window_cannot_be_removed(timed, clock):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)
    clock.advance(REMOVAL_WINDOW + timedelta(seconds=1))
    before = snapshot(store)

    response = client.post(remove_url(me.secret, wish.id))
    assert response.status_code == 403, "documented as 403, not 409"
    assert snapshot(store) == before, "a refusal must change nothing at all"


def test_the_window_edge_is_exclusive_over_http(timed, clock):
    """Exactly at the window the wish already stays; a moment earlier it goes."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)

    clock.advance(REMOVAL_WINDOW)
    assert client.post(remove_url(me.secret, wish.id)).status_code == 403
    assert me.wish_texts == ["Wollsocken"]

    clock.advance(-timedelta(microseconds=1))
    assert client.post(remove_url(me.secret, wish.id)).status_code == 303
    assert me.wishes == []


def test_the_403_page_explains_itself_and_is_not_the_full_list_page(timed, clock):
    """Two different 409s would share one error page, which is why this is a
    403: the participant has to read the right explanation."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)
    clock.advance(REMOVAL_WINDOW)

    response = client.post(remove_url(me.secret, wish.id))
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert "voll" not in response.text.lower(), "that is the wish-cap copy"


def test_removing_an_unknown_id_is_a_404_and_changes_nothing(timed):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    before = snapshot(store)

    response = client.post(remove_url(me.secret, "nosuchwish"))
    assert response.status_code == 404
    assert snapshot(store) == before


@pytest.mark.parametrize("bad", ["", "..", "%2e%2e%2f", "a" * 300, "a/b"])
def test_a_malformed_wish_id_cannot_remove_anything(timed, bad):
    """No `pattern` on the path parameter, for the same reason the secret has
    none: a detailed 422 for a malformed id and a bare 404 for an unknown one
    would be an observable difference. Either way nothing may change."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    before = snapshot(store)

    response = client.post(remove_url(me.secret, bad))
    assert 400 <= response.status_code < 500
    assert snapshot(store) == before


def test_removing_twice_is_a_404_the_second_time(timed):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)

    assert client.post(remove_url(me.secret, wish.id)).status_code == 303
    assert client.post(remove_url(me.secret, wish.id)).status_code == 404
    assert me.wishes == []


def test_another_participants_secret_cannot_remove_your_wish(timed):
    """The secret scopes the lookup, so knowing an id buys nothing."""
    store, client = timed
    victim, other = store.participants[0], store.participants[1]
    add(client, victim.secret, "Wollsocken")
    wish = only_wish(store, victim)
    before = snapshot(store)

    response = client.post(remove_url(other.secret, wish.id))
    assert response.status_code == 404
    assert snapshot(store) == before
    assert victim.wish_texts == ["Wollsocken"]


def test_an_unknown_secret_cannot_remove_anything(timed):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)
    before = snapshot(store)

    response = client.post(remove_url(UNKNOWN_SECRET, wish.id))
    assert response.status_code == 404
    assert snapshot(store) == before


@pytest.mark.parametrize("method", ["delete", "put", "patch", "get"])
def test_only_post_reaches_the_remove_path(timed, method):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)
    before = snapshot(store)

    response = getattr(client, method)(remove_url(me.secret, wish.id))
    assert response.status_code == 405
    assert snapshot(store) == before


def test_removal_frees_a_slot_under_the_cap_over_http(timed):
    store, client = timed
    me = store.participants[0]
    for i in range(MAX_WISHES):
        assert add(client, me.secret, f"Geschenk {i}").status_code == 303
    assert add(client, me.secret, "einer zu viel").status_code == 409

    assert client.post(remove_url(me.secret, me.wishes[0].id)).status_code == 303
    assert add(client, me.secret, "jetzt passt es").status_code == 303
    assert me.wish_texts[-1] == "jetzt passt es"


# -- what the page shows, and to whom -------------------------------------


def test_only_a_wish_inside_the_window_gets_a_remove_control(timed, clock):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    wish = only_wish(store, me)

    fresh = client.get(f"/{me.secret}").text
    assert "Entfernen" in fresh
    assert remove_url(me.secret, wish.id) in fresh
    assert own_list(fresh).count("<button") == 1, "one control for one wish"

    clock.advance(REMOVAL_WINDOW)
    aged = client.get(f"/{me.secret}").text
    assert "Wollsocken" in aged, "the wish itself stays on the page"
    assert "Entfernen" not in aged, "the control goes once the window closes"
    assert remove_url(me.secret, wish.id) not in aged
    assert own_list(aged).count("<button") == 0, "nothing left to press"


def test_the_santees_wishes_never_get_a_remove_control(clock):
    """It is not the reader's list. Asserted on the santa's page while the
    santee's wish is as fresh as it can be."""
    store = Store.start(NAMES4, seed=42, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)
    a, b = walk_cycle(store)[:2]

    add(client, b.secret, "Wollsocken")
    wish = only_wish(store, b)

    page = client.get(f"/{a.secret}").text
    assert "Wollsocken" in page, "the santa does see the wish"
    assert "Entfernen" not in page
    assert wish.id not in page, "the santee's ids never reach another page"


def test_the_polled_json_says_which_of_my_wishes_are_removable(timed, clock):
    """The page re-renders from this, so removability has to come through it --
    otherwise a poll would resurrect a button the server no longer honours."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "alt")
    clock.advance(REMOVAL_WINDOW - timedelta(minutes=1))
    add(client, me.secret, "neu")
    clock.advance(timedelta(minutes=2))

    wishes = client.get(f"/{me.secret}/wishes").json()["me"]["wishes"]
    assert [w["text"] for w in wishes] == ["alt", "neu"]
    assert [w["removable"] for w in wishes] == [False, True]
    assert all(w["id"] for w in wishes)


def test_the_page_and_the_json_agree_on_removability(timed, clock):
    """Server-rendered and polled must not disagree, or the list would flicker
    between two different sets of buttons."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "alt")
    clock.advance(REMOVAL_WINDOW - timedelta(minutes=1))
    add(client, me.secret, "neu")
    clock.advance(timedelta(minutes=2))

    page = client.get(f"/{me.secret}").text
    for w in client.get(f"/{me.secret}/wishes").json()["me"]["wishes"]:
        assert (remove_url(me.secret, w["id"]) in page) == w["removable"]


def test_a_migrated_wish_shows_no_remove_control(tmp_path, clock):
    """The conservative migration, on the page: a wish restored from a file
    written before timestamps existed is permanent, so it gets no button."""
    path = tmp_path / "wishes.json"
    old = {
        "version": 2,
        "roster": list(NAMES3),
        "participants": [
            {
                "key": "Alice#0",
                "name": "Alice",
                "secret": "a" * 15,
                "recipient": "Bob#0",
                "wishes": ["Wollsocken"],
            },
            {
                "key": "Bob#0",
                "name": "Bob",
                "secret": "b" * 15,
                "recipient": "Carol#0",
                "wishes": [],
            },
            {
                "key": "Carol#0",
                "name": "Carol",
                "secret": "c" * 15,
                "recipient": "Alice#0",
                "wishes": [],
            },
        ],
    }
    path.write_text(json.dumps(old), encoding="utf-8")
    store = Store.start(NAMES3, seed=5, path=path, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)
    me = store.by_secret("a" * 15)

    page = client.get(f"/{me.secret}").text
    assert "Wollsocken" in page
    assert "Entfernen" not in page
    wish = only_wish(store, me)
    assert client.post(remove_url(me.secret, wish.id)).status_code == 403
    assert me.wish_texts == ["Wollsocken"]


def test_a_removal_survives_a_restart(tmp_path, clock):
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path, now=clock)
    me = first.participants[0]
    with TestClient(create_app(first), follow_redirects=False) as c:
        for wish in ("Wollsocken", "Fahrrad"):
            assert add(c, me.secret, wish).status_code == 303
        assert c.post(remove_url(me.secret, me.wishes[0].id)).status_code == 303

    second = Store.start(NAMES3, seed=5, path=path, now=clock)
    assert second.participants[0].wish_texts == ["Fahrrad"]
    with TestClient(create_app(second), follow_redirects=False) as c:
        page = c.get(f"/{me.secret}").text
    assert "Wollsocken" not in page
    assert "Fahrrad" in page


def test_the_page_script_removes_a_wish_without_navigating(client, store):
    """Same reason as the add path: a navigation destroys the <audio> element
    and the music stops. One delegated listener, so a re-rendered list keeps
    working."""
    me = store.participants[0]
    script = script_code(client.get(f"/{me.secret}/app.js").text)
    assert 'myBox.addEventListener("submit"' in script
    assert "renderOwnList" in script
    assert "Entfernen" in script
    assert "innerHTML" not in script
    # The same POST helper as the add path, so the two cannot drift apart.
    assert script.count("function post(") == 1
    assert 'redirect: "manual"' in script


def test_the_page_script_never_decides_removability_itself(client, store):
    """It renders the server's flag. No clock arithmetic, no stored deadline --
    a stale page must not be able to grant anything."""
    me = store.participants[0]
    script = script_code(client.get(f"/{me.secret}/app.js").text)
    assert "wish.removable" in script
    for banned in ("Date.now", "new Date", "getTime", "REMOVAL", "3 * 60 * 60"):
        assert banned not in script


# -- the countdown ---------------------------------------------------------


def countdowns(page):
    """Every ``data-left`` value on the page, in order."""
    return [int(v) for v in re.findall(r'data-left="(\d+)"', page)]


def test_the_page_says_how_long_a_wish_stays_removable(timed, clock):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    clock.advance(timedelta(minutes=19))

    page = client.get(f"/{me.secret}").text
    left = int((REMOVAL_WINDOW - timedelta(minutes=19)).total_seconds())
    assert countdowns(own_list(page)) == [left], "the server seeds the countdown itself"
    assert templates.remaining_label(left) in page
    assert "noch 2 Std. 41 Min." in page, "sensibly rounded, in German"


def test_the_countdown_is_there_without_javascript_too(timed, clock):
    """It does not tick without the script, but it must not be mute: the
    server-rendered page states the remaining time at render time."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    clock.advance(timedelta(hours=2, minutes=30))

    page = visible_text(client.get(f"/{me.secret}").text)
    assert "noch 30 Min." in page
    assert "Entfernen" in page


def test_the_rendered_countdown_shrinks_as_the_clock_advances(timed, clock):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")

    seen = []
    for _ in range(8):
        seen.append(countdowns(own_list(client.get(f"/{me.secret}").text)))
        clock.advance(timedelta(minutes=30))

    assert seen[0] == [int(REMOVAL_WINDOW.total_seconds())]
    flat = [v[0] for v in seen if v]
    assert flat == sorted(flat, reverse=True), "it may only ever shrink"
    assert all(v >= 0 for v in flat)
    assert seen[-1] == [], "past the window there is no countdown at all"


def test_a_permanent_wish_says_so_instead_of_counting_down(timed, clock):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    clock.advance(REMOVAL_WINDOW)

    page = client.get(f"/{me.secret}").text
    assert countdowns(own_list(page)) == []
    assert "Entfernen" not in page
    listing = visible_text(own_list(page))
    assert templates.PERMANENT_LABEL in listing
    assert "noch " not in listing, "no half-finished countdown is left behind"


def test_a_migrated_wish_has_no_countdown(tmp_path, clock):
    """No timestamp means nothing to count down -- and nothing is invented."""
    path = tmp_path / "wishes.json"
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "roster": list(NAMES3),
                "participants": [
                    {
                        "key": "Alice#0",
                        "name": "Alice",
                        "secret": "a" * 15,
                        "recipient": "Bob#0",
                        "wishes": ["Wollsocken"],
                    },
                    {
                        "key": "Bob#0",
                        "name": "Bob",
                        "secret": "b" * 15,
                        "recipient": "Carol#0",
                        "wishes": [],
                    },
                    {
                        "key": "Carol#0",
                        "name": "Carol",
                        "secret": "c" * 15,
                        "recipient": "Alice#0",
                        "wishes": [],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    store = Store.start(NAMES3, seed=5, path=path, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)

    page = client.get("/" + "a" * 15).text
    assert countdowns(own_list(page)) == []
    assert templates.PERMANENT_LABEL in visible_text(own_list(page))


def test_the_santa_is_told_a_wish_is_not_settled_yet(clock):
    """The santa's reason for wanting this: do not go and buy something the
    santee is still free to take back."""
    store = Store.start(NAMES4, seed=42, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)
    a, b = walk_cycle(store)[:2]
    add(client, b.secret, "Wollsocken")
    clock.advance(timedelta(minutes=19))

    page = client.get(f"/{a.secret}").text
    left = int((REMOVAL_WINDOW - timedelta(minutes=19)).total_seconds())
    assert countdowns(santee_list(page)) == [left]
    assert templates.provisional_label(left) in page
    assert "noch 2 Std. 41 Min. änderbar" in visible_text(page)


def test_the_santa_sees_no_indicator_once_the_wish_is_fixed(clock):
    store = Store.start(NAMES4, seed=42, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)
    a, b = walk_cycle(store)[:2]
    add(client, b.secret, "Wollsocken")
    clock.advance(REMOVAL_WINDOW)

    page = client.get(f"/{a.secret}").text
    assert "Wollsocken" in page, "the wish itself is still there"
    assert countdowns(santee_list(page)) == []
    assert "änderbar" not in visible_text(santee_list(page))
    # Nothing is announced to the santa about permanence either: from their
    # side a settled wish is simply a wish.
    assert templates.PERMANENT_LABEL not in visible_text(santee_list(page))


def test_the_santa_is_told_in_different_words_than_the_owner(clock):
    """Same seconds, two sentences: the owner can still act, the santa cannot
    and only needs to know whether to wait."""
    store = Store.start(NAMES4, seed=42, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)
    a, b = walk_cycle(store)[:2]
    add(client, b.secret, "Wollsocken")

    santa_page = visible_text(client.get(f"/{a.secret}").text)
    owner_page = visible_text(own_list(client.get(f"/{b.secret}").text))

    assert "änderbar" in santa_page
    assert "Entfernen" not in santa_page, "it is not the santa's list to change"
    assert "Entfernen" in owner_page
    assert "änderbar" not in owner_page


def test_both_ends_count_down_the_same_wish_identically(clock):
    """One clock reading, one number, two pages. If these could disagree, one
    of the two would be telling somebody the wrong thing."""
    store = Store.start(NAMES4, seed=42, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)
    a, b = walk_cycle(store)[:2]
    add(client, b.secret, "Wollsocken")

    for _ in range(8):
        clock.advance(timedelta(minutes=25))
        santa = countdowns(santee_list(client.get(f"/{a.secret}").text))
        owner = countdowns(own_list(client.get(f"/{b.secret}").text))
        assert santa == owner, "the same wish, the same seconds, both ends"
    assert santa == owner == [], "and both stop at the same moment"


def test_the_santees_half_still_carries_no_id_anywhere(clock):
    """The asymmetry survives the new indicator: the santa gained a countdown
    and still has no way to name -- and therefore to remove -- a wish."""
    store = Store.start(NAMES4, seed=42, now=clock)
    client = TestClient(create_app(store), follow_redirects=False)
    a, b = walk_cycle(store)[:2]
    add(client, b.secret, "Wollsocken")
    wish = store.by_secret(b.secret).wishes[0]

    page = client.get(f"/{a.secret}").text
    assert "Wollsocken" in page
    assert countdowns(santee_list(page)) != [], "the countdown is there"
    assert wish.id not in page, "the id never reaches another page"
    assert "/remove" not in santee_list(page)
    assert "<form" not in santee_list(page)

    body = client.get(f"/{a.secret}/wishes").json()["recipient"]["wishes"]
    assert [set(w) for w in body] == [{"text", "removable_seconds"}]
    assert "added_at" not in client.get(f"/{a.secret}/wishes").text


def test_the_polled_json_carries_the_countdown(timed, clock):
    """The page re-renders from this, so the seconds have to come through it --
    that re-synchronisation is what keeps local ticking from drifting."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "alt")
    clock.advance(REMOVAL_WINDOW - timedelta(minutes=1))
    add(client, me.secret, "neu")
    clock.advance(timedelta(minutes=2))

    wishes = client.get(f"/{me.secret}/wishes").json()["me"]["wishes"]
    assert [w["removable"] for w in wishes] == [False, True]
    assert wishes[0]["removable_seconds"] == 0
    assert wishes[1]["removable_seconds"] == int(
        (REMOVAL_WINDOW - timedelta(minutes=2)).total_seconds()
    )


def test_the_json_never_sends_a_deadline_for_the_client_to_subtract(timed):
    """Seconds remaining, never an absolute time: a phone with a wrong clock
    would otherwise show nonsense, or offer a control the server will refuse."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")

    raw = client.get(f"/{me.secret}/wishes").text
    wish = client.get(f"/{me.secret}/wishes").json()["me"]["wishes"][0]
    assert set(wish) == {"id", "text", "removable", "removable_seconds"}
    assert "added_at" not in raw, "the stored timestamp never leaves the server"
    assert str(store.participants[0].wishes[0].added_at.year) not in raw


def test_the_page_and_the_json_agree_on_the_countdown(timed, clock):
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    clock.advance(timedelta(minutes=7))

    page = client.get(f"/{me.secret}").text
    wishes = client.get(f"/{me.secret}/wishes").json()["me"]["wishes"]
    assert countdowns(own_list(page)) == [
        w["removable_seconds"] for w in wishes if w["removable"]
    ]


def test_the_page_script_ticks_the_countdown_locally(client, store):
    """Once a second, not once a poll: a countdown that jumps in 20-second
    steps looks broken, and the last seconds are when somebody is watching."""
    me = store.participants[0]
    script = script_code(client.get(f"/{me.secret}/app.js").text)
    assert "setInterval(tick, 1000)" in script
    assert "data-left" in script
    assert "removable_seconds" in script
    assert "innerHTML" not in script
    # Ticking is cosmetic: reaching zero re-syncs with the server rather than
    # becoming the authority on what is removable.
    assert "poll()" in script
    for banned in ("Date.now", "new Date", "getTime"):
        assert banned not in script, "no clock arithmetic: skew would show"


def test_the_script_and_the_server_word_a_duration_the_same_way(client, store):
    """Two renderers, one wording. The no-JS page is server-rendered and the
    ticking label is built in the browser, and they must not disagree."""
    me = store.participants[0]
    script = client.get(f"/{me.secret}/app.js").text

    for seconds in (9660, 7200, 3600, 3599, 61, 59, 1, 0):
        label = templates.remaining_label(seconds)
        # Every literal the server's wording is assembled from has to exist in
        # the script, so changing one side alone breaks this.
        for fragment in re.findall(r"[^\d]+", label):
            assert fragment.strip() == "" or fragment in script, fragment
    assert templates.PERMANENT_LABEL in script
    assert '"noch "' in script


# -- the music controls ----------------------------------------------------


def test_the_participant_page_carries_the_mute_control(client, store):
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    assert 'id="mute"' in page
    assert 'class="player"' in page
    assert ".player{" in page, "player.CSS is injected into the inline style"
    # Shipped hidden; player.JS claims it. A dead button is worse than none.
    assert 'id="player" hidden' in page


def test_mute_is_the_only_music_control(client, store):
    """One button, no slider: the phone has volume keys, and a slider beside
    the heading costs width a 390px screen cannot spare. Playback still starts
    at the reduced default volume rather than full blast."""
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    assert 'id="vol"' not in page
    assert 'type="range"' not in page
    assert "input[type=range]" not in page
    # The audio element itself is untouched: no controls, targeted by id.
    audio = page[page.index("<audio") : page.index("</audio>")]
    assert audio.startswith(f'<audio id="bgm" src="/{me.secret}/music.wav"')
    assert "controls" not in audio, "the browser's own player stays hidden"


def test_the_served_script_is_all_three_scripts_player_first(client, store):
    """Order is load-bearing: player.JS sets the level before APP_JS tries to
    play, or the first moment of audio comes out at full volume."""
    me = store.participants[0]
    served = client.get(f"/{me.secret}/app.js").text
    assert served.startswith(player.JS)
    assert templates.APP_JS in served
    assert decor.JS in served
    assert served.index(player.JS) < served.index(templates.APP_JS)
    assert served.index(templates.APP_JS) < served.index(decor.JS)


def test_the_remove_button_carries_the_countdown_inside_it(timed, clock):
    """One tap target: the action and the time it stays available are two
    spans inside the same button, not a button with a label beside it."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    clock.advance(timedelta(minutes=19))
    listing = own_list(client.get(f"/{me.secret}").text)

    assert listing.count("<button") == 1
    button = listing[listing.index("<button") : listing.index("</button>")]
    assert "Entfernen" in button, "the action is inside the button"
    assert "noch 2 Std. 41 Min." in button, "and so is the countdown"
    assert 'data-left="9660"' in button, "the tick hook moved onto the button"
    # Nothing is left outside it that could be tapped and miss.
    after = listing[listing.index("</button>") :]
    assert "noch " not in after
    assert "Entfernen" not in after


def test_the_remove_button_announces_both_halves_to_a_screen_reader(timed, clock):
    """ "Entfernen noch 2 Std. 41 Min." read straight out is a fragment, so
    the button carries the whole sentence as its label."""
    store, client = timed
    me = store.participants[0]
    add(client, me.secret, "Wollsocken")
    clock.advance(timedelta(minutes=19))
    page = client.get(f"/{me.secret}").text

    left = int((REMOVAL_WINDOW - timedelta(minutes=19)).total_seconds())
    assert f'aria-label="{templates.removal_label(left)}"' in page
    label = templates.removal_label(left)
    assert "entfernen" in label.lower(), "the action"
    assert templates.remaining_label(left) in label, "and the remaining time"


def test_the_remove_button_stays_a_comfortable_tap_target(client, store):
    """It grew a second line, so the 44px floor has to be stated, not hoped
    for -- and it is a destructive control."""
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    css = page[page.index("<style>") : page.index("</style>")]
    rule = css[css.index(".btn-rm{") : css.index("}", css.index(".btn-rm{"))]
    assert "min-height:44px" in rule
    assert "inline-flex" in rule, "two lines stacked inside one button"


def test_the_script_words_both_sentences_like_the_server(client, store):
    """Four renderers in two languages -- server and browser, owner and santa
    -- and exactly two sentences between them."""
    me = store.participants[0]
    script = client.get(f"/{me.secret}/app.js").text

    for seconds in (9660, 3600, 61, 1):
        duration = templates.remaining_label(seconds)
        # Each sentence is its own wording wrapped around the shared duration,
        # so splitting on the duration yields exactly the parts that side
        # contributes -- and the script has to spell each of them the same.
        for builder in (templates.removal_label, templates.provisional_label):
            parts = builder(seconds).split(duration)
            assert len(parts) == 2, "both sentences are built around the duration"
            for part in parts:
                assert part == "" or part in script, part
        # And the duration's own literals, with the numbers taken out.
        for fragment in re.findall(r"[^\d]+", duration):
            assert fragment.strip() == "" or fragment in script, fragment


def test_the_script_ticks_both_lists_and_tells_them_apart(client, store):
    """One ticker, two kinds of node: the owner's countdown lives in a button
    whose other span must survive the update, the santa's is a bare note."""
    me = store.participants[0]
    script = script_code(client.get(f"/{me.secret}/app.js").text)
    assert 'document.querySelectorAll("[data-left]")' in script
    assert 'data-kind") === "remove"' in script
    assert ".rm-left" in script, "the button's countdown span, not the button"
    assert "fixOwn" in script and "fixSantee" in script
    assert "innerHTML" not in script


# -- link preview ----------------------------------------------------------


def test_the_link_preview_gives_nothing_away(client, store):
    """A participant link is a capability URL.

    Pasted into a group chat it is unfurled for everyone in the room, and
    fetched by the provider's crawler. So the card must not name the owner,
    the recipient, or any wish -- the same reason <title> is generic.
    """
    me = store.participants[0]
    santee = store.recipient_of(me)
    store.add_wish(santee.secret, "Wollsocken")

    page = client.get(f"/{me.secret}").text
    head = page[: page.index("</head>")]

    for participant in store.participants:
        assert participant.name not in head
    assert "Wollsocken" not in head
    assert 'property="og:title" content="Secret Santa"' in head
    assert 'name="twitter:card"' in head


def test_the_preview_image_url_is_absolute(client, store):
    """Scrapers do not resolve a relative og:image."""
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    match = re.search(r'<meta property="og:image" content="([^"]+)"', page)
    assert match, "og:image is declared"
    assert match.group(1).startswith("http"), match.group(1)
    assert match.group(1).endswith("/card.png")


def test_the_preview_image_is_a_png_behind_the_secret(client, store):
    me = store.participants[0]
    response = client.get(f"/{me.secret}/card.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
    # Keyed by the secret like every other route.
    assert client.get("/wrongsecret/card.png").status_code == 404
    # Crawlers probe with HEAD before fetching.
    assert client.head(f"/{me.secret}/card.png").status_code == 200


def test_the_preview_image_is_the_same_for_everybody(client, store):
    """It depends on nothing, so it can never become a side channel."""
    a, b = store.participants[0], store.participants[1]
    assert (
        client.get(f"/{a.secret}/card.png").content
        == client.get(f"/{b.secret}/card.png").content
    )


# -- byte ranges on the audio ----------------------------------------------


def test_audio_advertises_range_support(client, store):
    """iOS Safari will not play a media source that cannot do ranges.

    It probes with `Range: bytes=0-1` before anything else; a 200 with the
    whole body in reply and it gives up silently. This is why the music played
    on a desktop and not on a phone.
    """
    me = store.participants[0]
    response = client.get(f"/{me.secret}/music.wav")
    assert response.status_code == 200
    assert response.headers["accept-ranges"] == "bytes"


def test_the_ios_probe_gets_a_partial_response(client, store):
    from secretsanta import music

    me = store.participants[0]
    response = client.get(f"/{me.secret}/music.wav", headers={"Range": "bytes=0-1"})
    assert response.status_code == 206
    assert response.content == music.WAV_BYTES[:2]
    assert response.headers["content-range"] == f"bytes 0-1/{len(music.WAV_BYTES)}"


@pytest.mark.parametrize(
    "header, expected",
    [
        ("bytes=100-199", slice(100, 200)),
        ("bytes=1000-", slice(1000, None)),
        ("bytes=-500", slice(-500, None)),
    ],
)
def test_range_requests_return_the_right_bytes(client, store, header, expected):
    from secretsanta import music

    me = store.participants[0]
    response = client.get(f"/{me.secret}/music.wav", headers={"Range": header})
    assert response.status_code == 206
    assert response.content == music.WAV_BYTES[expected]


@pytest.mark.parametrize("header", ["bytes=99999999-", "bytes=abc", "bytes=-0"])
def test_an_unsatisfiable_range_is_refused(client, store, header):
    from secretsanta import music

    me = store.participants[0]
    response = client.get(f"/{me.secret}/music.wav", headers={"Range": header})
    assert response.status_code == 416
    assert response.headers["content-range"] == f"bytes */{len(music.WAV_BYTES)}"


def test_a_range_request_still_needs_the_secret(client, store):
    response = client.get("/wrongsecret/music.wav", headers={"Range": "bytes=0-1"})
    assert response.status_code == 404


def test_the_page_does_not_carry_noindex(client, store):
    """noindex blocks preview generation in several unfurlers.

    It protected almost nothing here: the URLs are unguessable and unlinked,
    so a crawler can only reach one if the link was published, and at that
    point the secret is already out.
    """
    me = store.participants[0]
    page = client.get(f"/{me.secret}").text
    robots = re.search(r'<meta name="robots" content="([^"]*)"', page)
    assert robots, "a robots directive is still declared"
    assert "noindex" not in robots.group(1)
