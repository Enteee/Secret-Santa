"""The round: identities, assignments, secrets, and the state file.

A round is a pure function of ``--seed`` and the *set* of participants: the same
seed reproduces the same assignment and the same links, regardless of the order
the names were typed in. The state file is still the better way to survive a
restart, because it also preserves the wishes -- which no seed can.

Wishlists grow, and only shrink inside one narrow window: ``add_wish``
appends, ``remove_wish`` takes a wish back for ``REMOVAL_WINDOW`` after it was
added, and nothing rewrites an entry ever. Both mutations hold the same lock,
persist through the same atomic ``save()``, and roll back the in-memory list if
that save fails.

The removal window is evaluated against ``self.now()`` -- an injectable clock,
so tests can age a wish past the window without sleeping -- and never against
anything a client sent.

Because the seed reproduces every link, the seed is a master secret. See
``make_secret``.
"""

import hashlib
import json
import os
import random
import secrets
import string
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from .models import (
    MAX_WISHES,
    REMOVAL_WINDOW,
    OwnWishlistView,
    SanteeWishView,
    StoredWishes,
    Wish,
    WishlistView,
    WishView,
    utcnow,
)

#: Version 2 dropped the ``submitted`` flag when wishlists became append-only.
#: Version 3 turned each wish from a bare string into a record with an id and
#: an ``added_at`` timestamp, so a recent wish can be removed again.
STATE_VERSION = 3
#: Versions we can still read, migrated on load; the next save writes
#: ``STATE_VERSION``, so each migration happens exactly once.
#:
#: * v1 -> v2: the ``submitted`` flag is dropped. An append-only list has
#:   nothing to lock, so nothing is lost.
#: * v1/v2 -> v3: each bare string becomes a record with a fresh id and
#:   **no** ``added_at``. A missing timestamp means permanent (see
#:   ``models.Wish``). This is deliberately the conservative direction: a
#:   migration must never hand somebody the ability to delete a wish they
#:   could not delete before, and inventing "added just now" for every old
#:   wish would do exactly that -- it would make a whole restored wishlist
#:   deletable for three hours after every restart.
READABLE_STATE_VERSIONS = frozenset({1, 2, STATE_VERSION})

SECRET_LEN = 15
SECRET_ALPHABET = string.ascii_letters + string.digits
# blake2b personalisation, max 16 bytes. Domain-separates secret derivation so
# the same seed could safely key something else later.
_SECRET_PERSON = b"secretsanta/v1"


class WishLimitReached(Exception):
    """A participant is at ``MAX_WISHES`` and cannot append another.

    Not a product rule -- an abuse backstop. See ``models.MAX_WISHES``.
    """


class WishNotFound(Exception):
    """No wish with that id on this participant's list."""


class WishNotRemovable(Exception):
    """That wish is older than ``REMOVAL_WINDOW``: it stays, permanently."""


class StateError(Exception):
    """The state file is corrupt, or does not match the given roster."""


@dataclass
class Participant:
    key: str  # stable identity derived from argv position, e.g. "Bob#1"
    name: str  # display name, may be duplicated across participants
    secret: str
    recipient: str  # the KEY of the recipient -- never a name, two Bobs differ
    # Only ``Store.add_wish`` and ``Store.remove_wish`` touch this list, both
    # under ``Store.lock``, and neither ever reorders or rewrites an entry.
    wishes: list[Wish] = field(default_factory=list)

    @property
    def wish_texts(self) -> list[str]:
        """Just the texts, in order. For callers that do not care about ids."""
        return [w.text for w in self.wishes]


def roster_keys(names: list[str]) -> list[str]:
    """``["Bob", "Alice", "Bob"] -> ["Bob#0", "Alice#0", "Bob#1"]``.

    Identity from argv position, so two people with the same name do not share
    one wishlist.
    """
    seen: dict[str, int] = {}
    keys: list[str] = []
    for n in names:
        i = seen.get(n, 0)
        seen[n] = i + 1
        keys.append(f"{n}#{i}")
    return keys


def make_secret(seed: int, key: str) -> str:
    """Derive one participant's secret from the seed and their roster key.

    Deterministic on purpose: the same ``--seed`` and the same roster reproduce
    the exact same links, so a round can be re-created without a state file.

    Derived through a *keyed hash* rather than sequential draws from one PRNG
    stream, which matters because a secret is a write capability -- it locks a
    wishlist forever. With a shared Mersenne Twister stream, one leaked secret
    (plus the printed seed, or enough observed output) reveals all the others;
    with blake2b keyed on the seed, each secret is independent of every other.

    The seed itself is therefore a master secret: it derives every link. Do not
    paste it anywhere you would not paste the links themselves.
    """
    seed_key = hashlib.blake2b(
        repr(seed).encode("utf-8"), digest_size=64, person=_SECRET_PERSON
    ).digest()
    digest = hashlib.blake2b(
        key.encode("utf-8"), key=seed_key, digest_size=32, person=_SECRET_PERSON
    ).digest()
    # 256 bits of digest down to 15 base62 characters (~89 bits); the resulting
    # modulo bias is on the order of 2**-160 and irrelevant here.
    value = int.from_bytes(digest, "big")
    base = len(SECRET_ALPHABET)
    chars = []
    for _ in range(SECRET_LEN):
        value, remainder = divmod(value, base)
        chars.append(SECRET_ALPHABET[remainder])
    return "".join(chars)


def state_path_for(directory: Path, seed: int) -> Path:
    """One state file per seed.

    Naming the file after the seed is what makes a run without --seed start
    clean: a fresh random seed names a file that does not exist yet, so there is
    no previous round to adopt.
    """
    return directory / f"round-{seed}.json"


def _build_round(names: list[str], seed: int) -> list[Participant]:
    keys = roster_keys(names)
    n = len(keys)

    # Shuffle the *sorted keys*, so the cycle is a function of the seed and the
    # set of participants only -- never of argv order. That matters now that
    # secrets are seed-derived: the same seed reproduces the same links, so if
    # the assignment still depended on argv order, retyping the roster in a
    # different order would leave every link working while silently pointing it
    # at a different recipient. A local Random instead of random.seed(), which
    # would mutate global state.
    cycle = sorted(keys)
    random.Random(seed).shuffle(cycle)

    # One Hamiltonian cycle: cycle[i] gives to cycle[i+1], so nobody draws
    # themselves (n == 1 is the degenerate exception and cannot be helped).
    recipient_of_key = {cycle[i]: cycle[(i + 1) % n] for i in range(n)}

    return [
        Participant(
            key=keys[i],
            name=names[i],
            secret=make_secret(seed, keys[i]),
            recipient=recipient_of_key[keys[i]],
            wishes=[],
        )
        for i in range(n)
    ]


class Store:
    """Holds the round. Every mutation goes through ``lock``.

    ``now`` is the clock, injected rather than called straight out of
    ``datetime``: the removal window is a comparison against it, and a time
    rule nobody can test is a time rule that rots. Tests replace it to age a
    wish past the window without sleeping; production never passes it.
    """

    def __init__(
        self,
        roster: list[str],
        participants: list[Participant],
        path: Path | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.lock = threading.Lock()
        self.path = path
        #: A public attribute on purpose, so a test can swap it out after
        #: construction as well as at it. Always returns aware UTC.
        self.now: Callable[[], datetime] = now or utcnow
        self.roster = roster
        self.participants = participants
        self._by_key = {p.key: p for p in participants}
        self._by_secret = {p.secret: p for p in participants}

    # -- construction ----------------------------------------------------

    @classmethod
    def start(
        cls,
        names: list[str],
        seed: int,
        path: Path | None = None,
        new_round: bool = False,
        now: Callable[[], datetime] | None = None,
    ) -> "Store":
        if path is not None and not new_round and path.exists():
            return cls._load(path, names, now=now)

        store = cls(list(names), _build_round(names, seed), path, now=now)
        if path is not None:
            # Write immediately at startup so a permissions or mount problem
            # fails loudly at launch, not when a participant taps submit.
            store.save()
        return store

    @classmethod
    def _load(
        cls,
        path: Path,
        names: list[str],
        now: Callable[[], datetime] | None = None,
    ) -> "Store":
        # The file is operator-editable and bind-mounted in Docker, so validate
        # it defensively. A malicious file cannot cause XSS -- all rendering is
        # autoescaped -- so this is about lengths, duplicates and referential
        # integrity, not escaping.
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateError(f"{path}: cannot be read: {exc}") from exc

        if not isinstance(raw, dict):
            raise StateError(f"{path}: not a JSON object")
        if raw.get("version") not in READABLE_STATE_VERSIONS:
            raise StateError(
                f"{path}: version {raw.get('version')!r}, expected one of "
                f"{sorted(READABLE_STATE_VERSIONS)}"
            )

        roster = raw.get("roster")
        if not isinstance(roster, list) or not all(isinstance(x, str) for x in roster):
            raise StateError(f"{path}: 'roster' must be a list of names")

        # Multiset compare: reordering argv is a likely operator accident and is
        # harmless, because we load the stored assignment instead of
        # re-deriving it. Adding or removing a person is the real change.
        if Counter(roster) != Counter(names):
            raise StateError(
                f"{path}: participant list does not match the stored round.\n"
                f"  stored: {sorted(roster)}\n"
                f"  given:  {sorted(names)}\n"
                "Use the same list, or draw a new round with --new-round "
                "(discards all links and wishes)."
            )

        entries = raw.get("participants")
        if not isinstance(entries, list):
            raise StateError(f"{path}: 'participants' must be a list")
        if len(entries) != len(roster):
            raise StateError(
                f"{path}: {len(entries)} participants, but {len(roster)} in the roster"
            )

        participants: list[Participant] = []
        for i, e in enumerate(entries):
            participants.append(cls._load_participant(path, i, e))

        keys = [p.key for p in participants]
        if len(set(keys)) != len(keys):
            raise StateError(f"{path}: duplicate keys in 'participants'")
        secret_values = [p.secret for p in participants]
        if len(set(secret_values)) != len(secret_values):
            raise StateError(f"{path}: duplicate secrets in 'participants'")
        known = set(keys)
        for p in participants:
            if p.recipient not in known:
                raise StateError(
                    f"{path}: {p.key!r} gives to {p.recipient!r}, which does not exist"
                )

        return cls(list(roster), participants, path, now=now)

    @staticmethod
    def _load_participant(path: Path, i: int, e: object) -> Participant:
        where = f"{path}: participants[{i}]"
        if not isinstance(e, dict):
            raise StateError(f"{where}: not a JSON object")
        for name in ("key", "name", "secret", "recipient"):
            if name not in e:
                raise StateError(f"{where}: '{name}' is missing")
            if not isinstance(e[name], str):
                raise StateError(f"{where}: '{name}' must be a string")
        for name in ("key", "secret", "recipient"):
            if not e[name]:
                raise StateError(f"{where}: '{name}' is empty")
        # Note what is NOT checked: a version-1 entry still carries
        # 'submitted', and it is read by nothing and validated by nothing. An
        # append-only list has no lock to restore, so the flag is dropped here
        # and is gone from the next save. That is the whole v1 -> v2 migration.

        wishes = e.get("wishes", [])
        if not isinstance(wishes, list):
            raise StateError(f"{where}: 'wishes' must be a list")
        # Two accepted entry shapes, so a v1/v2 file still loads:
        #   v3:    {"id": "...", "text": "...", "added_at": "...|null"}
        #   v1/v2: "Wollsocken"
        # A bare string migrates to a record with a fresh id and no timestamp,
        # which models.Wish treats as permanent -- never as "added just now".
        for w in wishes:
            if not isinstance(w, (str, dict)):
                raise StateError(
                    f"{where}: 'wishes' entries must be objects or strings"
                )
        # Cap first, then re-validate through the one model that owns the rules,
        # so a hand-edited file cannot smuggle in a 21st or an over-long wish.
        try:
            cleaned = StoredWishes(wishes=list(wishes)[:MAX_WISHES]).wishes
        except ValidationError as exc:
            raise StateError(f"{where}: 'wishes' is invalid: {exc}") from exc

        return Participant(
            key=e["key"],
            name=e["name"],
            secret=e["secret"],
            recipient=e["recipient"],
            wishes=cleaned,
        )

    # -- lookups ---------------------------------------------------------

    def by_secret(self, secret: str) -> Participant | None:
        return self._by_secret.get(secret)

    def by_key(self, key: str) -> Participant | None:
        return self._by_key.get(key)

    def recipient_of(self, p: Participant) -> Participant:
        # Referential integrity is checked at build and at load time.
        return self._by_key[p.recipient]

    def view(self, p: Participant) -> WishlistView:
        """How somebody *else* sees this list: no ids, so no controls.

        The countdown comes along, because a santa needs to know whether a
        wish is settled before they go and buy it. Everything that could
        *address* a wish stays out -- see ``models.SanteeWishView``.
        """
        return WishlistView(
            name=p.name,
            wishes=[
                SanteeWishView(
                    text=w.text,
                    removable_seconds=self.removable_seconds(w),
                )
                for w in p.wishes
            ],
        )

    def own_view(self, p: Participant) -> OwnWishlistView:
        """How this participant sees their own list: with ids and removability.

        ``removable`` is decided here, from ``self.now()``, and is a rendering
        hint only -- ``remove_wish`` decides again, inside the lock.
        """
        return OwnWishlistView(
            name=p.name,
            wishes=[
                WishView(
                    id=w.id,
                    text=w.text,
                    removable=self.is_removable(w),
                    removable_seconds=self.removable_seconds(w),
                )
                for w in p.wishes
            ],
        )

    def removable_seconds(self, w: Wish) -> int:
        """Whole seconds this wish stays removable. 0 once it is permanent.

        Seconds *remaining*, deliberately, not the deadline it was computed
        from: the page counts down from this number locally, so a reader whose
        own clock is wrong still sees the truth. Both this and the enforcement
        in ``remove_wish`` read the same ``self.now()``, so the countdown and
        the rule cannot disagree about which clock they mean.

        Truncated rather than rounded, so it never claims more time than there
        is, and never negative.
        """
        if not self.is_removable(w) or w.added_at is None:
            return 0
        left = (w.added_at + REMOVAL_WINDOW) - self.now()
        return max(0, int(left.total_seconds()))

    def is_removable(self, w: Wish) -> bool:
        """Is this wish still inside its removal window?

        The window is **exclusive** at the far edge: at an age of exactly
        ``REMOVAL_WINDOW`` the wish is already permanent. An exclusive bound is
        the safer of the two to get wrong by a microsecond.

        Two cases answer "no" without a comparison:

        * no recorded timestamp -- a wish migrated from an older state file
          (see ``READABLE_STATE_VERSIONS``); treated as added long ago.
        * a timestamp in the future -- only reachable through a hand-edited
          file or a clock that jumped backwards. A negative age would otherwise
          satisfy "younger than three hours" and keep the wish removable for as
          long as the timestamp is ahead of us.
        """
        if w.added_at is None:
            return False
        age = self.now() - w.added_at
        return age.total_seconds() >= 0 and age < REMOVAL_WINDOW

    def duplicate_names(self) -> list[str]:
        """Names that appear more than once, so the CLI can warn that the
        printed link list carries identical labels."""
        counts = Counter(p.name for p in self.participants)
        return [
            n for n in dict.fromkeys(p.name for p in self.participants) if counts[n] > 1
        ]

    def links(self, print_host: str, port: int) -> list[str]:
        lines = [
            f"{p.name}: https://{print_host}:{port}/{p.secret}"
            for p in self.participants
        ]
        # Shuffled so the print order does not reveal the assignment chain.
        # SystemRandom, not the seeded PRNG: the seed is printed to stdout.
        secrets.SystemRandom().shuffle(lines)
        return lines

    # -- writes ----------------------------------------------------------

    def add_wish(self, secret: str, wish: str) -> Wish:
        """Append one wish and return the record that was stored.

        The ``added_at`` stamp is taken from ``self.now()`` -- the server clock,
        never anything a caller passed in -- and is what the removal window is
        measured from.
        """
        p = self._by_secret[secret]  # KeyError on unknown secret
        record = Wish(text=wish, added_at=self.now())
        with self.lock:
            # Read the current list *inside* the lock and append to a copy of
            # it. Building the new list outside would make two simultaneous
            # adds race on a stale snapshot and one would silently clobber the
            # other -- and both of those wishes are somebody's, so losing
            # either is as bad as a deletion.
            before = p.wishes
            if len(before) >= MAX_WISHES:
                raise WishLimitReached(p.key)
            p.wishes = before + [record]
            try:
                self.save()
            except OSError:
                # Never show a wish we failed to persist: it would vanish on
                # the next restart.
                p.wishes = before
                raise
        return record

    def remove_wish(self, secret: str, wish_id: str) -> Participant:
        """Remove one wish by id, if it is still inside its removal window.

        Addressed by id, never by list position: removal shifts the list, so an
        index that was right when the page rendered can point at a different
        wish by the time the request arrives -- and the page re-renders itself
        from a poll every 20 seconds, so that race is routine rather than
        exotic. An id cannot drift onto its neighbour.

        Raises ``WishNotFound`` for an id that is not on this list (including
        one that a concurrent request just removed) and ``WishNotRemovable``
        for one past the window. Neither leaves any trace: the list is
        untouched and nothing is written.
        """
        p = self._by_secret[secret]  # KeyError on unknown secret
        with self.lock:
            before = p.wishes
            target = next((w for w in before if w.id == wish_id), None)
            if target is None:
                raise WishNotFound(wish_id)
            # Re-decide inside the lock. The hint the page rendered may be
            # minutes old, and a page left open across the window's end must
            # not be able to delete anything.
            if not self.is_removable(target):
                raise WishNotRemovable(wish_id)
            # Rebuild by identity of the id, so every other wish -- and every
            # other id -- survives exactly as it was.
            p.wishes = [w for w in before if w.id != wish_id]
            try:
                self.save()
            except OSError:
                # Never hide a wish we failed to persist the removal of: it
                # would come back on the next restart.
                p.wishes = before
                raise
        return p

    def as_dict(self) -> dict:
        return {
            "version": STATE_VERSION,
            "roster": list(self.roster),
            "participants": [
                {
                    "key": p.key,
                    "name": p.name,
                    "secret": p.secret,
                    "recipient": p.recipient,
                    # One object per wish: hand-editable, and unambiguous
                    # about which text the timestamp belongs to. `added_at` is
                    # always present; null means "no recorded time", which
                    # models.Wish reads as permanent.
                    "wishes": [
                        {
                            "id": w.id,
                            "text": w.text,
                            "added_at": (
                                w.added_at.isoformat() if w.added_at else None
                            ),
                        }
                        for w in p.wishes
                    ],
                }
                for p in self.participants
            ],
        }

    def save(self) -> None:
        """Atomically replace the state file. No-op without a path."""
        if self.path is None:
            return
        path = self.path
        directory = path.parent if str(path.parent) else Path(".")
        # 0700 on creation: this directory holds rounds full of secrets. Only
        # applied when we create it; an existing directory is left alone.
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)

        blob = json.dumps(self.as_dict(), ensure_ascii=False, indent=2, sort_keys=True)
        # mkstemp in the *target's own directory*: os.replace is atomic only
        # within a filesystem, and the container state dir is a bind mount, so
        # the default temp dir would make EXDEV near-certain. mkstemp also
        # creates mode 0600 and os.replace preserves it, so this credential
        # store ends up 0600 with no chmod -- open(tmp, "w") would instead
        # honour the umask.
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        # fsync the directory too, so the rename itself is durable.
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
