"""Unit tests for secretsanta.models.

Every non-ASCII character is written as an escape on purpose: the whole point of
these cases is the exact code point, and a literal zero-width or bidi character
in the source would be invisible to the next reader (and easy to lose to an
editor that normalises files).
"""

import unicodedata

import pytest
from pydantic import ValidationError

from secretsanta.models import (
    MAX_WISHES,
    MAX_WISH_LEN,
    REMOVAL_WINDOW,
    OwnWishlistView,
    SanteeWishView,
    StoredWishes,
    Wish,
    WishSubmission,
    WishlistView,
    WishView,
    clean_wish,
    new_wish_id,
    utcnow,
)

# General categories that must never survive cleaning.
STRIPPED = {"Cc", "Cf", "Cs", "Co", "Cn"}

U_NFD = "u\u0308ber"  # u + COMBINING DIAERESIS
U_NFC = "\u00fcber"  # LATIN SMALL LETTER U WITH DIAERESIS
ZWSP = "\u200b"  # ZERO WIDTH SPACE (Cf)
ZWJ = "\u200d"  # ZERO WIDTH JOINER (Cf)
BOM = "\ufeff"  # ZERO WIDTH NO-BREAK SPACE / BOM (Cf)
RLO = "\u202e"  # RIGHT-TO-LEFT OVERRIDE (Cf) -- visual spoofing
LRO = "\u202d"  # LEFT-TO-RIGHT OVERRIDE (Cf)
PDF = "\u202c"  # POP DIRECTIONAL FORMATTING (Cf)
LRI = "\u2066"  # LEFT-TO-RIGHT ISOLATE (Cf)
PDI = "\u2069"  # POP DIRECTIONAL ISOLATE (Cf)
NBSP = "\u00a0"  # NO-BREAK SPACE (Zs: whitespace, not a format character)
PUA = "\ue000"  # private use (Co)
LONE_SURROGATE = "\ud800"  # Cs -- reachable via a hand-edited state file

# Inputs chosen to hit every branch of clean_wish: whitespace at both ends and
# in runs, tabs and newlines, NFD vs NFC, zero-width formatting characters,
# bidi overrides, raw control characters, a lone surrogate (json.loads happily
# decodes "\ud800", so an operator-edited state file can produce one), private
# use, and combining marks on their own.
NASTY = [
    "",
    " ",
    "      ",
    "\t",
    "\n",
    "\r\n\t ",
    "Wollsocken",
    "   Wollsocken   ",
    "Woll    socken",
    "Woll\tsocken",
    "Woll\nsocken",
    "Woll\r\n\t socken",
    U_NFD,
    U_NFC,
    "Gru\u0308\u00dfe   aus\tdem\nNorden",
    f"a{ZWSP}b",
    f"a{ZWJ}b",
    f"a{BOM}b",
    f"{RLO}evil",
    f"a{LRO}b{PDF}c",
    f"a{LRI}b{PDI}c",
    "a\x00b",
    "a\x07b",
    "a\x1bb",
    "\x7f",
    f"a{LONE_SURROGATE}b",
    f"a{PUA}b",
    f"a{NBSP}b",
    "e\u0301" * 50,
    "\u0301",
    "\U0001f384 Weihnachtsbaum",
    "a" * (MAX_WISH_LEN + 50),
]


@pytest.mark.parametrize("raw", NASTY)
def test_clean_wish_is_idempotent(raw):
    """Load-bearing: the state-file loader re-cleans already-cleaned wishes on
    every start, so a second pass must be a no-op -- otherwise a stored wish
    would drift a little on each restart, and a wish must never change."""
    once = clean_wish(raw)
    assert clean_wish(once) == once


@pytest.mark.parametrize("raw", NASTY)
def test_clean_wish_output_shape(raw):
    out = clean_wish(raw)
    assert out == out.strip(), "no leading or trailing whitespace may survive"
    assert "  " not in out, "whitespace runs must be collapsed"
    assert all(
        unicodedata.category(c) not in STRIPPED for c in out
    ), "control, format, surrogate, private-use and unassigned characters must go"
    assert out == unicodedata.normalize("NFC", out), "output must already be NFC"


def test_clean_wish_normalises_to_nfc():
    assert U_NFD != U_NFC, "the two literals must really differ before cleaning"
    assert clean_wish(U_NFD) == U_NFC
    assert clean_wish(U_NFD) == clean_wish(U_NFC)
    assert len(clean_wish(U_NFD)) == len(U_NFC) == 4


def test_clean_wish_strips_control_and_bidi_characters():
    assert clean_wish(f"a\x00\x07\x1b{RLO}{ZWSP}{BOM}b") == "ab"
    for bad in (ZWSP, ZWJ, BOM, RLO, LRO, PDF, LRI, PDI, PUA, "\x00", "\x07", "\x7f"):
        assert bad not in clean_wish(f"x{bad}y")
    # A bidi override on its own leaves nothing behind.
    assert clean_wish(RLO) == ""
    assert clean_wish(LONE_SURROGATE) == ""


def test_clean_wish_collapses_whitespace():
    assert clean_wish("  Woll    socken  ") == "Woll socken"
    assert clean_wish(f"a{NBSP}b") == "a b"
    assert clean_wish(f"Woll{NBSP}{NBSP} socken") == "Woll socken"
    assert clean_wish("   ") == ""


def test_tabs_and_newlines_become_a_space_not_nothing():
    """A tab or newline separates two words, so it must collapse to a space.

    This is a word-boundary question, not cosmetics: dropping the character
    outright glues the words together ("Fahrrad\nBuch" -> "FahrradBuch").
    Tab, CR and LF are category Cc, so a clean_wish that strips the Cc class
    before collapsing whitespace loses the boundary. Reachable through an
    operator-edited state file, where the text is not passed through a browser
    text input first.
    """
    assert clean_wish("a\tb") == "a b"
    assert clean_wish("a\nb") == "a b"
    assert clean_wish("Fahrrad\nBuch") == "Fahrrad Buch"
    assert clean_wish("  Woll\r\n\tsocken  ") == "Woll socken"


# -- WishSubmission: one wish, appended -------------------------------------


def test_a_single_wish_is_accepted_and_cleaned():
    assert WishSubmission(wish="Wollsocken").wish == "Wollsocken"
    assert WishSubmission(wish="  Woll    socken  ").wish == "Woll socken"
    assert WishSubmission(wish=f"{U_NFD}{RLO}   alles").wish == f"{U_NFC} alles"


@pytest.mark.parametrize("raw", ["", " ", "\t", "\r\n\t ", RLO, ZWSP, BOM])
def test_a_blank_wish_is_rejected(raw):
    """There are no fixed slots any more, so an empty field is a mis-tap, not
    "I have fewer wishes than slots". Appending "" would be nonsense."""
    with pytest.raises(ValidationError):
        WishSubmission(wish=raw)


def test_a_missing_wish_field_is_rejected():
    """``wish`` has no default: a POST with no field at all must not append."""
    with pytest.raises(ValidationError):
        WishSubmission()


def test_wish_of_exactly_max_length_is_accepted():
    wish = "a" * MAX_WISH_LEN
    assert WishSubmission(wish=wish).wish == wish


def test_wish_one_character_too_long_is_rejected_not_truncated():
    """Truncation would be the bug: storing something other than what was
    typed, for an entry that can never be edited afterwards."""
    with pytest.raises(ValidationError):
        WishSubmission(wish="a" * (MAX_WISH_LEN + 1))


def test_wish_that_only_fits_after_cleaning_is_accepted():
    """The length rule applies to the cleaned value, not the raw input.

    Two words that are exactly the limit once joined by a single space, padded
    with whitespace that cleaning collapses away.
    """
    left = "a" * (MAX_WISH_LEN // 2)
    right = "b" * (MAX_WISH_LEN - len(left) - 1)
    cleaned = f"{left} {right}"
    raw = f"   {left}     {right}  "
    assert len(cleaned) == MAX_WISH_LEN
    assert len(raw) > MAX_WISH_LEN
    assert WishSubmission(wish=raw).wish == cleaned


def test_wish_still_too_long_after_cleaning_is_rejected():
    raw = "  " + "a" * 100 + "    " + "a" * 100 + "  "
    with pytest.raises(ValidationError):
        WishSubmission(wish=raw)


def test_a_submission_carries_one_wish_only():
    """No list field anywhere on the write path: one POST appends one wish, so
    there is no way to replace a whole list in a single request."""
    assert set(WishSubmission.model_fields) == {"wish"}


# -- Wish: one stored record ----------------------------------------------


def test_a_wish_gets_an_id_and_no_timestamp_by_default():
    w = Wish(text="Wollsocken")
    assert w.text == "Wollsocken"
    assert len(w.id) == 10 and w.id.isalnum()
    assert w.added_at is None, "a record is not dated unless somebody dates it"


def test_wish_ids_are_unique_in_practice():
    assert len({new_wish_id() for _ in range(5000)}) == 5000


def test_a_wish_cleans_its_text_like_a_submission():
    assert Wish(text="  Woll    socken  ").text == "Woll socken"
    assert Wish(text=f"{U_NFD}{RLO}   alles").text == f"{U_NFC} alles"


def test_a_wish_allows_blank_text_where_a_submission_refuses_it():
    """The split is deliberate: a submission is somebody pressing a button, a
    record is a line in a hand-editable file. StoredWishes drops the blanks."""
    assert Wish(text="   ").text == ""
    with pytest.raises(ValidationError):
        WishSubmission(wish="   ")


def test_a_wish_rejects_an_over_long_text():
    with pytest.raises(ValidationError):
        Wish(text="a" * (MAX_WISH_LEN + 1))


def test_a_bare_string_migrates_to_a_record():
    """The version-1/2 on-disk shape. No timestamp is invented for it."""
    w = Wish.model_validate("Wollsocken")
    assert (w.text, w.added_at) == ("Wollsocken", None)
    assert w.id


@pytest.mark.parametrize("bad", ["", "a" * 65, "../etc", "ab cd", "ab/cd", "ab-cd"])
def test_a_wish_id_outside_base62_is_rejected(bad):
    """The id is interpolated into a URL path and compared for equality; a
    hand-edited file must not be able to put a path segment in there."""
    with pytest.raises(ValidationError):
        Wish(id=bad, text="Wollsocken")


def test_a_wish_timestamp_must_carry_an_offset():
    from datetime import datetime, timezone

    naive = datetime(2026, 11, 29, 16, 4, 5)
    with pytest.raises(ValidationError):
        Wish(text="Wollsocken", added_at=naive)
    aware = naive.replace(tzinfo=timezone.utc)
    assert Wish(text="Wollsocken", added_at=aware).added_at == aware


def test_a_wish_timestamp_is_normalised_to_utc():
    from datetime import datetime, timedelta, timezone

    berlin = timezone(timedelta(hours=1))
    w = Wish(text="Wollsocken", added_at=datetime(2026, 11, 29, 17, 0, tzinfo=berlin))
    assert w.added_at == datetime(2026, 11, 29, 16, 0, tzinfo=timezone.utc)
    assert w.added_at.utcoffset() == timedelta(0)


def test_a_wish_timestamp_round_trips_through_isoformat():
    """The stored shape: ISO-8601 with an explicit offset, read back by
    fromisoformat without losing anything."""
    from datetime import datetime

    w = Wish(text="Wollsocken", added_at=utcnow())
    text = w.added_at.isoformat()
    assert text.endswith("+00:00")
    assert datetime.fromisoformat(text) == w.added_at
    assert Wish(text="Wollsocken", added_at=text).added_at == w.added_at


# -- StoredWishes: the whole list, off disk --------------------------------


def texts(stored):
    """The wish texts of a StoredWishes, in order."""
    return [w.text for w in stored.wishes]


def test_stored_wishes_defaults_to_empty():
    assert StoredWishes().wishes == []
    assert StoredWishes(wishes=[]).wishes == []


def test_stored_wishes_keeps_order_and_duplicates():
    """The list IS the history, minus whatever was removed in time: no
    sorting, no dedup, no reordering."""
    many = ["Buch", "Fahrrad", "Buch", "Wollsocken"]
    assert texts(StoredWishes(wishes=many)) == many


def test_stored_wishes_drops_blanks_rather_than_refusing():
    """A hand-edited file with a stray empty string must not stop the party."""
    assert texts(StoredWishes(wishes=["  ", "Wollsocken", "\t"])) == ["Wollsocken"]
    assert texts(StoredWishes(wishes=[RLO, "", " \n "])) == []


def test_stored_wishes_accepts_a_full_list():
    full = [f"wish {i}" for i in range(MAX_WISHES)]
    assert texts(StoredWishes(wishes=full)) == full


def test_stored_wishes_rejects_more_than_the_cap():
    with pytest.raises(ValidationError):
        StoredWishes(wishes=[f"wish {i}" for i in range(MAX_WISHES + 1)])


def test_stored_wishes_accepts_records_and_bare_strings_together():
    """A half-migrated, hand-edited file still loads."""
    stored = StoredWishes(
        wishes=[
            "Wollsocken",
            {
                "id": "abc123",
                "text": "Fahrrad",
                "added_at": "2026-11-29T16:00:00+00:00",
            },
        ]
    )
    assert texts(stored) == ["Wollsocken", "Fahrrad"]
    assert stored.wishes[0].added_at is None, "an undated entry stays undated"
    assert stored.wishes[1].id == "abc123"


def test_stored_wishes_rejects_two_wishes_with_the_same_id():
    """Removal names a wish by id, so one id must mean one wish."""
    with pytest.raises(ValidationError):
        StoredWishes(
            wishes=[
                {"id": "abc123", "text": "Wollsocken"},
                {"id": "abc123", "text": "Fahrrad"},
            ]
        )


def test_stored_wishes_gives_bare_strings_distinct_ids():
    stored = StoredWishes(wishes=["Buch", "Buch", "Buch"])
    ids = [w.id for w in stored.wishes]
    assert len(set(ids)) == 3


def test_stored_wishes_rejects_an_over_long_entry():
    with pytest.raises(ValidationError):
        StoredWishes(wishes=["ok", "a" * (MAX_WISH_LEN + 1)])


def test_stored_wishes_cleans_every_entry():
    assert texts(StoredWishes(wishes=[f"{U_NFD}{RLO}   alles"])) == [f"{U_NFC} alles"]


# -- the limits ------------------------------------------------------------


def test_limits_have_the_documented_values():
    assert (MAX_WISHES, MAX_WISH_LEN) == (20, 100)


def test_the_removal_window_is_three_hours():
    """The user's figure, in one place. Everything else -- the server check,
    the OpenAPI text, the page copy -- derives from this constant."""
    from datetime import timedelta

    assert REMOVAL_WINDOW == timedelta(hours=3)


def test_the_wish_cap_is_generous_enough_to_be_invisible():
    """It is an abuse backstop, not a product rule: no real wishlist reaches
    it, which is why no page mentions it."""
    assert MAX_WISHES > 3


# -- WishlistView ----------------------------------------------------------


def test_wishlist_view_has_exactly_two_states():
    """No submitted flag: a list either has wishes or it does not, and more may
    arrive at any time."""
    assert set(WishlistView.model_fields) == {"name", "wishes"}
    assert WishlistView(name="Bob", wishes=[]).wishes == []
    shown = WishlistView(name="Bob", wishes=[{"text": "Buch"}]).wishes
    assert [w.text for w in shown] == ["Buch"]


def test_wishlist_view_keeps_the_order_it_was_given():
    ordered = ["Buch", "Fahrrad", "Wollsocken"]
    view = WishlistView(name="Bob", wishes=[{"text": t} for t in ordered])
    assert [w.text for w in view.wishes] == ordered


def test_the_santees_view_carries_a_countdown_but_never_an_id():
    """Structural, not a template rule: there is nowhere to put an id, so no
    amount of template editing can grow a remove control on somebody else's
    wishes -- a removal is addressed by id and this view has none.

    The countdown *is* here, because the santa needs to know whether a wish is
    settled before they go shopping.
    """
    assert WishlistView.model_fields["wishes"].annotation == list[SanteeWishView]
    assert set(SanteeWishView.model_fields) == {"text", "removable_seconds"}
    assert "id" not in SanteeWishView.model_fields
    assert "removable" not in SanteeWishView.model_fields


def test_the_santees_countdown_defaults_to_settled_and_is_never_negative():
    assert SanteeWishView(text="Buch").removable_seconds == 0
    with pytest.raises(ValidationError):
        SanteeWishView(text="Buch", removable_seconds=-1)


def test_the_two_halves_of_the_page_render_from_different_types():
    """The asymmetry is the safety property: one view can name a wish, the
    other cannot, and no template sees both shapes."""
    assert WishlistView.model_fields["wishes"].annotation == list[SanteeWishView]
    assert OwnWishlistView.model_fields["wishes"].annotation == list[WishView]
    assert "id" in WishView.model_fields


def test_the_own_view_carries_an_id_a_flag_and_a_countdown():
    own = OwnWishlistView(
        name="Bob",
        wishes=[
            WishView(id="abc123", text="Buch", removable=True, removable_seconds=99)
        ],
    )
    assert set(WishView.model_fields) == {
        "id",
        "text",
        "removable",
        "removable_seconds",
    }
    assert own.wishes[0].removable is True
    assert own.wishes[0].id == "abc123"
    assert own.wishes[0].removable_seconds == 99


def test_the_countdown_defaults_to_zero_and_can_never_be_negative():
    """Seconds *remaining*, so a negative value is meaningless -- and a
    permanent wish is the default case, not a special one."""
    assert WishView(id="abc123", text="Buch", removable=False).removable_seconds == 0
    with pytest.raises(ValidationError):
        WishView(id="abc123", text="Buch", removable=True, removable_seconds=-1)
