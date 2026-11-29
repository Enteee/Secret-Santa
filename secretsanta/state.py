"""The round: identities, assignments, secrets, and the state file.

A round is a pure function of ``--seed`` and the *set* of participants: the same
seed reproduces the same assignment and the same links, regardless of the order
the names were typed in. The state file is still the better way to survive a
restart, because it also preserves the wishes -- which no seed can.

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
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from .models import MAX_WISHES, WishSubmission, WishlistView

STATE_VERSION = 1

SECRET_LEN = 15
SECRET_ALPHABET = string.ascii_letters + string.digits
# blake2b personalisation, max 16 bytes. Domain-separates secret derivation so
# the same seed could safely key something else later.
_SECRET_PERSON = b"secretsanta/v1"


class AlreadySubmitted(Exception):
    """A participant tried to submit twice. Submission is one-shot."""


class StateError(Exception):
    """The state file is corrupt, or does not match the given roster."""


@dataclass
class Participant:
    key: str  # stable identity derived from argv position, e.g. "Bob#1"
    name: str  # display name, may be duplicated across participants
    secret: str
    recipient: str  # the KEY of the recipient -- never a name, two Bobs differ
    submitted: bool = False
    wishes: list[str] = field(default_factory=list)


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
            submitted=False,
            wishes=[],
        )
        for i in range(n)
    ]


class Store:
    """Holds the round. Mutating state goes through ``submit`` under ``lock``."""

    def __init__(
        self,
        roster: list[str],
        participants: list[Participant],
        path: Path | None = None,
    ) -> None:
        self.lock = threading.Lock()
        self.path = path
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
    ) -> "Store":
        if path is not None and not new_round and path.exists():
            return cls._load(path, names)

        store = cls(list(names), _build_round(names, seed), path)
        if path is not None:
            # Write immediately at startup so a permissions or mount problem
            # fails loudly at launch, not when a participant taps submit.
            store.save()
        return store

    @classmethod
    def _load(cls, path: Path, names: list[str]) -> "Store":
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
        if raw.get("version") != STATE_VERSION:
            raise StateError(
                f"{path}: version {raw.get('version')!r}, expected {STATE_VERSION}"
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

        return cls(list(roster), participants, path)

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
        if "submitted" not in e:
            raise StateError(f"{where}: 'submitted' is missing")
        if not isinstance(e["submitted"], bool):
            raise StateError(f"{where}: 'submitted' must be true or false")

        wishes = e.get("wishes", [])
        if not isinstance(wishes, list) or not all(isinstance(w, str) for w in wishes):
            raise StateError(f"{where}: 'wishes' must be a list of strings")
        # Cap first, then re-validate through the one model that owns the rules,
        # so a hand-edited file cannot smuggle in a 4th or an over-long wish.
        try:
            cleaned = WishSubmission(wishes=list(wishes)[:MAX_WISHES]).wishes
        except ValidationError as exc:
            raise StateError(f"{where}: 'wishes' is invalid: {exc}") from exc

        return Participant(
            key=e["key"],
            name=e["name"],
            secret=e["secret"],
            recipient=e["recipient"],
            submitted=e["submitted"],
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
        return WishlistView(name=p.name, submitted=p.submitted, wishes=list(p.wishes))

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

    def submit(self, secret: str, wishes: list[str]) -> Participant:
        p = self._by_secret[secret]  # KeyError on unknown secret
        with self.lock:
            # Re-check inside the lock: checking before it would let two
            # concurrent POSTs both pass, and two people tapping submit in the
            # same party minute is the normal case.
            if p.submitted:
                raise AlreadySubmitted(p.key)
            before_submitted, before_wishes = p.submitted, p.wishes
            p.submitted, p.wishes = True, list(wishes)
            try:
                self.save()
            except OSError:
                # Never claim an irreversible lock we failed to persist.
                p.submitted, p.wishes = before_submitted, before_wishes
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
                    "submitted": p.submitted,
                    "wishes": list(p.wishes),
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
