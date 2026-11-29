"""Validation models for wish submissions.

One model, one place: every write path (form POST, state-file load) funnels
through ``WishSubmission``, so the invariants below hold for data that reaches
disk no matter where it came from.
"""

import unicodedata
from typing import Annotated

from pydantic import BaseModel, Field, field_validator

MAX_WISHES = 3
# Single-line input, so this is a wish, not a paragraph. Long enough for
# "Wollsocken, Größe 43, am liebsten dunkelgrün" with room to spare.
MAX_WISH_LEN = 100

# Unicode general categories that have no business in a wish: Cc control
# characters, Cf format characters (this is what covers the RLO/LRO bidi
# overrides used to visually spoof text), Cs lone surrogates, Co private use,
# Cn unassigned.
_STRIP_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})


def clean_wish(raw: str) -> str:
    """Normalise one wish.

    MUST be idempotent -- ``clean_wish(clean_wish(x)) == clean_wish(x)``. The
    confirm page round-trips already-cleaned values through hidden form fields
    and they get cleaned a second time on submit, so a non-idempotent step here
    would mean the stored wish differs from the one the user confirmed. NFC,
    category stripping and ``" ".join(split())`` are each idempotent, so the
    composition is.
    """
    text = unicodedata.normalize("NFC", raw)
    # Whitespace is exempt from the category strip on purpose. Tab, CR and LF are
    # themselves Cc, so stripping the class first would delete the word boundary
    # and glue the words together ("Fahrrad\nBuch" -> "FahrradBuch"). Keep them
    # here and let split() below turn each run into a single space.
    text = "".join(
        c
        for c in text
        if c.isspace() or unicodedata.category(c) not in _STRIP_CATEGORIES
    )
    # Trim and collapse all whitespace runs (including tabs/newlines) to one space.
    return " ".join(text.split())


class WishSubmission(BaseModel):
    """0 to 3 wishes. Zero is a valid, locking submission."""

    wishes: Annotated[list[str], Field(max_length=MAX_WISHES)] = []

    @field_validator("wishes", mode="after")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        out = [clean_wish(x) for x in v]
        # Drop blanks *before* anything else: the HTML form always posts three
        # fields and most of them are empty, so an empty field must not count
        # against MAX_WISHES and must not be an error.
        out = [x for x in out if x]
        for x in out:
            if len(x) > MAX_WISH_LEN:
                # Reject, never truncate: the submission is irreversible, so
                # silently storing something other than what the user
                # confirmed is unacceptable.
                raise ValueError(f"a wish may be at most {MAX_WISH_LEN} characters")
        return out


class WishlistView(BaseModel):
    """What a template gets to render: never a secret, never a key."""

    name: str
    submitted: bool
    wishes: list[str]


class WishesResponse(BaseModel):
    """What the page polls for: my own entry and my santee's.

    Never includes a secret or a roster key -- only what the page already shows.
    """

    me: WishlistView
    recipient: WishlistView
