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
    WishSubmission,
    WishlistView,
    clean_wish,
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
    """Load-bearing: the confirm page round-trips cleaned values through hidden
    fields and they are cleaned again on submit, so a second pass must be a
    no-op or the stored wish differs from the one the user confirmed."""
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


# -- WishSubmission --------------------------------------------------------


def test_zero_wishes_is_valid():
    assert WishSubmission().wishes == []
    assert WishSubmission(wishes=[]).wishes == []


def test_three_empty_fields_are_not_an_error():
    """The HTML form always posts three wish fields, so the normal "I want
    nothing" submission arrives as three empty strings."""
    assert WishSubmission(wishes=["", "", ""]).wishes == []


def test_whitespace_only_entries_are_dropped():
    assert WishSubmission(wishes=["  ", "Wollsocken", "\t"]).wishes == ["Wollsocken"]
    assert WishSubmission(wishes=[RLO, "", " \n "]).wishes == []


def test_one_and_three_real_wishes_are_accepted():
    assert WishSubmission(wishes=["Wollsocken"]).wishes == ["Wollsocken"]
    three = ["Wollsocken", "Fahrrad", "Buch"]
    assert WishSubmission(wishes=three).wishes == three
    assert len(three) == MAX_WISHES


def test_four_non_empty_wishes_are_rejected():
    with pytest.raises(ValidationError):
        WishSubmission(wishes=["a", "b", "c", "d"])


def test_wish_of_exactly_max_length_is_accepted():
    wish = "a" * MAX_WISH_LEN
    assert WishSubmission(wishes=[wish]).wishes == [wish]


def test_wish_one_character_too_long_is_rejected_not_truncated():
    """Truncation would be the bug: storing something other than what the user
    confirmed, for an action that cannot be undone."""
    with pytest.raises(ValidationError):
        WishSubmission(wishes=["a" * (MAX_WISH_LEN + 1)])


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
    assert WishSubmission(wishes=[raw]).wishes == [cleaned]


def test_wish_still_too_long_after_cleaning_is_rejected():
    raw = "  " + "a" * 100 + "    " + "a" * 100 + "  "
    with pytest.raises(ValidationError):
        WishSubmission(wishes=[raw])


def test_submission_cleans_each_wish():
    assert WishSubmission(wishes=[f"{U_NFD}{RLO}   alles"]).wishes == [f"{U_NFC} alles"]


def test_limits_have_the_documented_values():
    assert (MAX_WISHES, MAX_WISH_LEN) == (3, 100)


# -- WishlistView ----------------------------------------------------------


def test_wishlist_view_carries_the_three_states():
    """submitted must be independent of wishes, or "submitted with no wishes"
    -- an explicitly allowed submission -- is not representable."""
    assert WishlistView(name="Bob", submitted=False, wishes=[]).submitted is False
    submitted_empty = WishlistView(name="Bob", submitted=True, wishes=[])
    assert submitted_empty.submitted is True and submitted_empty.wishes == []
    full = WishlistView(name="Bob", submitted=True, wishes=["Buch"])
    assert full.wishes == ["Buch"]
