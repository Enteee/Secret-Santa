"""Validation models for wishes.

A wishlist is **grow-mostly**: a participant adds one wish at a time, whenever
they like, and a wish may be taken back again only for ``REMOVAL_WINDOW`` after
it was added. After that it is permanent -- nothing can remove or change it.
There is no submit moment and no lock -- a list either has wishes or it does
not.

Three shapes, one rule set:

* ``WishSubmission`` -- the single wish arriving from the form.
* ``Wish`` -- one stored record: the text, when it was added, and a stable id.
  The id exists so removal can name a wish without using its list position:
  the list shifts when something is removed, so an index that was right when
  the page rendered could point at a different wish by the time the request
  arrives.
* ``StoredWishes`` -- a whole list arriving off disk, in either the current
  record shape or the older bare-string shape.

All of them run the same ``clean_wish`` and the same length cap, so the
invariants below hold for data that reaches disk no matter where it came from.

Every timestamp here is timezone-aware UTC. A naive datetime is rejected rather
than guessed at, because the removal window is a comparison against the server
clock and a silent local/UTC mix-up would hand out (or withhold) the ability to
delete.
"""

import secrets
import string
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from pydantic import BaseModel, Field, field_validator, model_validator

# Not a feature, a backstop. The secret in the URL is a write capability, so
# whoever holds a link could otherwise append forever and bloat the state file
# -- the one unbounded resource in this app. 20 is far more than any party
# wishlist needs (and bounds a participant's entry at ~2 KB), so a real user
# never meets it; the page therefore never mentions it, and the cap only ever
# surfaces as an error to someone who actually hit it.
MAX_WISHES = 20

#: How long a wish stays removable after it was added. The one place this
#: number is written down: the server compares against it, and the page copy
#: derives its wording from it, so the two can never drift apart.
#:
#: Evaluated against the **server** clock only. Nothing a client sends -- a
#: timestamp, an age, an "is removable" flag -- is ever consulted.
REMOVAL_WINDOW = timedelta(hours=3)

#: A wish id goes in a URL path, so keep it to characters that need no
#: escaping. 10 base62 characters is ~59 bits: ids are drawn fresh and never
#: reused, and a list holds at most ``MAX_WISHES`` of them, so a collision is
#: not a case worth writing code for.
WISH_ID_ALPHABET = string.ascii_letters + string.digits
WISH_ID_LEN = 10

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
    state-file loader re-cleans every already-cleaned wish on every start, so a
    non-idempotent step would quietly rewrite stored wishes a little more on
    each restart -- and a stored wish must never change by itself.

    NFC, category stripping and ``" ".join(split())`` are each idempotent, so
    the composition is.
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
    """Exactly one wish, on its way onto the end of a list.

    A blank wish is an error rather than a no-op. Under the old fixed-slot form
    an empty field was the normal way to say "I only have two wishes", so
    blanks had to be dropped silently; now the user types one wish and presses
    one button, so an empty field means they pressed it by accident and the
    honest answer is to say so instead of appending "".
    """

    wish: str

    @field_validator("wish", mode="after")
    @classmethod
    def _clean(cls, v: str) -> str:
        out = clean_wish(v)
        if not out:
            raise ValueError("a wish must not be empty")
        if len(out) > MAX_WISH_LEN:
            # Reject, never truncate: the wish can never be edited afterwards,
            # so silently storing something other than what was typed would be
            # unfixable by the user.
            raise ValueError(f"a wish may be at most {MAX_WISH_LEN} characters")
        return out


def new_wish_id() -> str:
    """A fresh id for one wish. Never reused -- not even after a removal.

    Drawn, not counted: a counter would have to be persisted alongside the list
    and would start handing out old numbers again the moment somebody
    hand-edited the file. ``secrets`` rather than ``random`` because the same
    module derives links, and there is no reason to have two sources of
    randomness with different guarantees in one state file.
    """
    return "".join(secrets.choice(WISH_ID_ALPHABET) for _ in range(WISH_ID_LEN))


def utcnow() -> datetime:
    """The server clock, always timezone-aware UTC. The only clock there is."""
    return datetime.now(timezone.utc)


class Wish(BaseModel):
    """One stored wish: the text, when it was added, and a stable id.

    ``added_at = None`` means **no recorded timestamp**, which is treated as
    "added long ago" and therefore permanent. That is what a wish migrated from
    an older state file looks like (see ``state.READABLE_STATE_VERSIONS``):
    guessing a timestamp for it could only ever hand somebody the ability to
    delete a wish they could not delete before, so it is never guessed.

    A bare string is accepted in place of a record, which is exactly the older
    on-disk shape -- it migrates to this model with a fresh id and no
    timestamp.
    """

    id: str = Field(default_factory=new_wish_id)
    text: str
    added_at: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_bare_text(cls, data: Any) -> Any:
        # The version-1/2 on-disk shape: "wishes": ["Wollsocken", ...].
        if isinstance(data, str):
            return {"text": data}
        return data

    @field_validator("id", mode="after")
    @classmethod
    def _check_id(cls, v: str) -> str:
        # This value is interpolated into a URL path and compared for equality;
        # anything outside the alphabet it was drawn from is a hand-edited file.
        if not v or len(v) > 64 or any(c not in WISH_ID_ALPHABET for c in v):
            raise ValueError("a wish id must be 1-64 base62 characters")
        return v

    @field_validator("text", mode="after")
    @classmethod
    def _clean(cls, v: str) -> str:
        out = clean_wish(v)
        if len(out) > MAX_WISH_LEN:
            # Reject, never truncate: a stored wish must stay what it was.
            raise ValueError(f"a wish may be at most {MAX_WISH_LEN} characters")
        # Blanks are *allowed* here and dropped by StoredWishes; the write path
        # refuses them (see WishSubmission). A record is storage, not a
        # submission, and refusing to start over a stray empty string in a
        # hand-edited file would be the wrong trade.
        return out

    @field_validator("added_at", mode="after")
    @classmethod
    def _must_be_aware(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return None
        if v.tzinfo is None or v.tzinfo.utcoffset(v) is None:
            # Never guessed: see the module docstring. A naive timestamp in a
            # hand-edited file is a question we refuse to answer by coin flip.
            raise ValueError("added_at must carry a UTC offset")
        return v.astimezone(timezone.utc)


class StoredWishes(BaseModel):
    """A whole list, as it comes back off disk.

    Same cleaning and same length cap as ``WishSubmission``, but blanks are
    dropped rather than refused: the state file is operator-editable, and a
    stray empty entry in it is not worth refusing to start a party over.

    Entries may be records or bare strings (the older shape); ``Wish`` migrates
    the latter. Duplicate ids *are* refused, because removal addresses a wish
    by id and two wishes answering to one id would make it ambiguous which one
    a request meant.
    """

    wishes: Annotated[list[Wish], Field(max_length=MAX_WISHES)] = []

    @field_validator("wishes", mode="after")
    @classmethod
    def _drop_blanks_and_check_ids(cls, v: list[Wish]) -> list[Wish]:
        out = [w for w in v if w.text]
        ids = [w.id for w in out]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate wish ids")
        return out


class SanteeWishView(BaseModel):
    """One of the santee's wishes, as their santa reads it.

    Carries **no id**, deliberately. Removal addresses a wish by id, so a view
    without one cannot be the input to a removal no matter what a template or a
    script does with it -- "the santa can never remove or edit their santee's
    wishes" is a property of this type rather than a rule somebody has to
    remember. ``WishView`` is the other half of that split.

    ``removable_seconds`` *is* here, though, because it answers a question the
    santa genuinely has: is this wish settled, or might it still vanish before
    I go shopping? Same number, same server clock, different wording on the
    page -- for the owner it means "you can still take this back", for the
    santa "this might still change". 0 means settled.
    """

    text: str
    removable_seconds: Annotated[int, Field(ge=0)] = 0


class WishlistView(BaseModel):
    """A list as somebody *else* reads it: the santee's half of the page.

    There is no ``submitted`` flag: the only two states are "no wishes yet" and
    "these wishes", and more may arrive at any time.
    """

    name: str
    wishes: list[SanteeWishView]


class WishView(BaseModel):
    """One of the participant's **own** wishes, as their page renders it.

    ``removable`` and ``removable_seconds`` are both computed on the server
    from the server clock (see ``REMOVAL_WINDOW``). They are rendering hints
    and nothing else: every removal request re-decides from scratch, inside the
    lock, so a client that lies about either -- or holds a page open until the
    window closes -- gains nothing.

    ``removable_seconds`` is the time **remaining**, never a deadline. An
    absolute timestamp would be subtracted from the reader's own clock, and a
    phone with a wrong clock would then show nonsense or offer a control the
    server is about to refuse. Seconds-remaining is skew-proof: the client
    counts down from it locally and re-synchronises on the next poll. It is 0
    exactly when ``removable`` is false, and never negative.
    """

    id: str
    text: str
    removable: bool
    removable_seconds: Annotated[int, Field(ge=0)] = 0


class OwnWishlistView(BaseModel):
    """The participant's own half of the page: ids and removability included."""

    name: str
    wishes: list[WishView]


class WishesResponse(BaseModel):
    """What the page polls for: my own entry and my santee's.

    Never includes a secret or a roster key -- only what the page already
    shows. The two halves are deliberately different types: ids and
    removability exist only on one's own list.
    """

    me: OwnWishlistView
    recipient: WishlistView
