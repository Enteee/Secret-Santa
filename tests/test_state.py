"""Unit tests for secretsanta.state."""

import json
import stat
import string
import threading
from datetime import datetime, timedelta, timezone

import pytest

from secretsanta.models import MAX_WISHES, MAX_WISH_LEN, REMOVAL_WINDOW
from secretsanta.state import (
    READABLE_STATE_VERSIONS,
    STATE_VERSION,
    Participant,
    StateError,
    Store,
    WishLimitReached,
    WishNotFound,
    WishNotRemovable,
    make_secret,
    roster_keys,
)

from .conftest import NAMES3, NAMES4, snapshot, walk_cycle

BASE62 = set(string.ascii_letters + string.digits)


def find(store, key):
    return next(p for p in store.participants if p.key == key)


# -- identity --------------------------------------------------------------


def test_roster_keys_numbers_duplicates_by_position():
    assert roster_keys(["Bob", "Alice", "Bob"]) == ["Bob#0", "Alice#0", "Bob#1"]
    assert roster_keys([]) == []
    assert roster_keys(["Bob", "Bob", "Bob"]) == ["Bob#0", "Bob#1", "Bob#2"]
    assert roster_keys(NAMES3) == ["Alice#0", "Bob#0", "Carol#0"]


def test_make_secret_is_fifteen_base62_characters():
    s = make_secret(1, "Alice#0")
    assert len(s) == 15
    assert set(s) <= BASE62


def test_make_secret_is_deterministic_in_seed_and_key():
    """The point of seed-derived secrets: same inputs, same link."""
    assert make_secret(7, "Alice#0") == make_secret(7, "Alice#0")
    assert make_secret(7, "Alice#0") != make_secret(8, "Alice#0")
    assert make_secret(7, "Alice#0") != make_secret(7, "Alice#1")


def test_make_secret_does_not_repeat_across_keys_or_seeds():
    """A collision would hand one participant another's write capability."""
    many = {make_secret(seed, f"P#{i}") for seed in range(40) for i in range(25)}
    assert len(many) == 1000


def test_one_secret_does_not_reveal_another():
    """Keyed hash, not a shared PRNG stream.

    With sequential draws from one seeded Mersenne Twister, a leaked secret
    (or the printed seed) exposes every other secret. Derivation is keyed per
    participant instead, so neighbouring keys produce unrelated output.
    """
    a = make_secret(7, "Alice#0")
    b = make_secret(7, "Alice#1")
    shared_prefix = 0
    for x, y in zip(a, b):
        if x != y:
            break
        shared_prefix += 1
    assert shared_prefix < 4  # no structural relationship between the two


# -- the round -------------------------------------------------------------


@pytest.mark.parametrize("n", [2, 3, 4, 7, 20])
def test_round_is_one_cycle_with_no_self_assignment(n):
    names = [f"P{i}" for i in range(n)]
    store = Store.start(names, seed=1)

    keys = [p.key for p in store.participants]
    recipients = [p.recipient for p in store.participants]

    assert len(keys) == n
    assert sorted(recipients) == sorted(keys), "every key receives exactly once"
    assert all(p.recipient != p.key for p in store.participants), "nobody draws self"
    assert len({p.secret for p in store.participants}) == n, "secrets are unique"
    # Following recipients from anyone must visit everybody: one cycle, not
    # several disjoint ones (which would leak who is in whose little loop).
    assert len({p.key for p in walk_cycle(store)}) == n


def test_lookups_round_trip(store):
    for p in store.participants:
        assert store.by_secret(p.secret) is p
        assert store.recipient_of(p).key == p.recipient
        view = store.view(p)
        assert (view.name, view.wishes) == (p.name, [])
    assert store.by_secret("nope") is None
    assert store.by_secret("") is None


def test_view_does_not_alias_the_stored_wish_list(store):
    p = store.participants[0]
    store.add_wish(p.secret, "Wollsocken")
    view = store.view(p)
    view.wishes.append("Fahrrad")
    assert p.wish_texts == ["Wollsocken"]


def test_same_seed_reproduces_the_whole_round():
    a = Store.start(NAMES4, seed=7)
    b = Store.start(NAMES4, seed=7)
    assert {p.key: p.recipient for p in a.participants} == {
        p.key: p.recipient for p in b.participants
    }
    # Links too, so a round can be re-created without a state file.
    assert {p.key: p.secret for p in a.participants} == {
        p.key: p.secret for p in b.participants
    }


def test_argv_order_does_not_change_the_round():
    """Seed + the *set* of names determines everything.

    Without this, retyping the roster in a different order would keep every
    link valid while silently repointing it at a different recipient.
    """
    a = Store.start(["Alice", "Bob", "Carol"], seed=7)
    b = Store.start(["Carol", "Alice", "Bob"], seed=7)
    assert {p.key: p.secret for p in a.participants} == {
        p.key: p.secret for p in b.participants
    }
    assert {p.key: p.recipient for p in a.participants} == {
        p.key: p.recipient for p in b.participants
    }


def test_a_different_seed_gives_different_links():
    a = Store.start(NAMES4, seed=7)
    b = Store.start(NAMES4, seed=8)
    assert {p.secret for p in a.participants}.isdisjoint(
        {p.secret for p in b.participants}
    )


def test_links_list_one_capability_url_per_participant(store):
    lines = store.links("example.org", 8443)
    assert len(lines) == len(store.participants)
    joined = "\n".join(lines)
    for p in store.participants:
        assert joined.count(p.secret) == 1
        assert f"https://example.org:8443/{p.secret}" in joined


def test_duplicate_names_are_reported_for_the_operator(store, dup_store):
    assert store.duplicate_names() == []
    assert dup_store.duplicate_names() == ["Bob"]


# -- duplicate names: the bug the key scheme exists to fix -----------------


def test_two_people_with_the_same_name_stay_separate(dup_store):
    assert [p.key for p in dup_store.participants] == ["Bob#0", "Alice#0", "Bob#1"]
    bob0, bob1 = find(dup_store, "Bob#0"), find(dup_store, "Bob#1")
    assert bob0.name == bob1.name == "Bob"
    assert bob0.secret != bob1.secret

    dup_store.add_wish(bob0.secret, "Wollsocken")

    assert bob0.wish_texts == ["Wollsocken"]
    assert bob1.wishes == []
    assert dup_store.by_secret(bob1.secret) is bob1
    assert dup_store.by_secret(bob0.secret) is bob0


def test_recipient_is_a_key_so_the_right_bob_receives(dup_store):
    for p in dup_store.participants:
        assert "#" in p.recipient
        assert dup_store.recipient_of(p).key == p.recipient


# -- add_wish: append-only -------------------------------------------------


def test_add_wish_appends_and_returns_the_record_it_stored(store):
    p = store.participants[0]
    returned = store.add_wish(p.secret, "Wollsocken")
    assert returned is p.wishes[-1]
    assert returned.text == "Wollsocken"
    assert returned.id, "every stored wish carries an id"
    assert returned.added_at is not None and returned.added_at.tzinfo is not None
    assert p.wish_texts == ["Wollsocken"]


def test_wishes_can_be_added_at_any_time_and_keep_their_order(store):
    """The whole point of the model: no slots, no submit moment, just appends."""
    p = store.participants[0]
    assert p.wishes == []
    added = ["Wollsocken", "Fahrrad", "Buch", "Ein Buch", "Wollsocken"]
    for wish in added:
        store.add_wish(p.secret, wish)
    assert p.wish_texts == added, "order preserved, duplicates kept, nothing dropped"
    ids = [w.id for w in p.wishes]
    assert len(set(ids)) == len(ids), "two identical texts still get distinct ids"


def test_the_store_offers_no_way_to_change_a_wish(store):
    """Enforced by absence: a wish's *text* can never be edited, and the only
    two wish operations are the append and the windowed removal.

    A test on the public surface rather than on a message, because the
    guarantee is structural -- if someone adds a third, this fails.
    """
    forbidden = ("clear", "edit", "replace", "set_wishes", "submit")
    for name in forbidden:
        assert not hasattr(store, name), f"Store.{name} would rewrite history"
    writers = [
        name
        for name in vars(Store)
        if not name.startswith("_")
        and callable(getattr(Store, name))
        and name not in ("start", "save", "as_dict")
        and "wish" in name
    ]
    assert sorted(writers) == [
        "add_wish",
        "remove_wish",
    ], "add_wish and remove_wish must be the only wish operations"


def test_adding_up_to_the_cap_works_and_the_next_one_raises(store):
    p = store.participants[0]
    for i in range(MAX_WISHES):
        store.add_wish(p.secret, f"wish {i}")
    assert len(p.wishes) == MAX_WISHES

    with pytest.raises(WishLimitReached):
        store.add_wish(p.secret, "one too many")
    assert len(p.wishes) == MAX_WISHES
    assert p.wish_texts[0] == "wish 0", "hitting the cap must not drop the oldest wish"


def test_the_cap_is_per_participant_not_per_round(store):
    a, b = store.participants[0], store.participants[1]
    for i in range(MAX_WISHES):
        store.add_wish(a.secret, f"wish {i}")
    with pytest.raises(WishLimitReached):
        store.add_wish(a.secret, "nope")
    # b is untouched by a's cap.
    store.add_wish(b.secret, "Wollsocken")
    assert b.wish_texts == ["Wollsocken"]


def test_add_wish_with_an_unknown_secret_raises_key_error(store):
    before = snapshot(store)
    with pytest.raises(KeyError):
        store.add_wish("nosuchsecret", "Wollsocken")
    assert snapshot(store) == before


def test_two_concurrent_adds_both_land(store):
    """Both wishes are somebody's, so one clobbering the other is as bad as a
    deletion. The append must read the current list inside the lock."""
    p = store.participants[0]
    start = threading.Barrier(8)
    errors: list[BaseException] = []

    def worker(i):
        try:
            start.wait(timeout=5)
            store.add_wish(p.secret, f"wish {i}")
        except BaseException as exc:  # noqa: BLE001 -- re-raised below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert errors == []
    assert sorted(p.wish_texts) == sorted(f"wish {i}" for i in range(8))


def test_concurrent_adds_are_all_persisted(tmp_path):
    """Same race, but through the atomic save: the file must end up holding
    every wish and still be readable JSON."""
    path = tmp_path / "wishes.json"
    store = Store.start(NAMES3, seed=5, path=path)
    p = store.participants[0]
    start = threading.Barrier(6)

    def worker(i):
        start.wait(timeout=5)
        store.add_wish(p.secret, f"wish {i}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    raw = json.loads(path.read_text(encoding="utf-8"))
    stored = next(e for e in raw["participants"] if e["key"] == p.key)
    assert sorted(w["text"] for w in stored["wishes"]) == sorted(
        f"wish {i}" for i in range(6)
    )


def test_add_wish_keeps_the_lock_around_the_mutation(store):
    assert isinstance(store.lock, type(threading.Lock()))


def test_save_without_a_path_is_a_no_op(store):
    assert store.path is None
    store.save()  # must not raise


# -- persistence -----------------------------------------------------------


def test_start_writes_the_file_immediately(tmp_path):
    path = tmp_path / "state" / "wishes.json"
    store = Store.start(NAMES3, seed=5, path=path)
    assert path.exists(), "a mount or permission problem must fail at launch"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == STATE_VERSION
    assert raw["roster"] == NAMES3
    assert {e["key"] for e in raw["participants"]} == {
        p.key for p in store.participants
    }
    assert store.path == path


def test_reload_preserves_secrets_and_wishes(tmp_path):
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path)
    secrets_before = {p.key: p.secret for p in first.participants}
    assignment = {p.key: p.recipient for p in first.participants}

    alice = find(first, "Alice#0")
    first.add_wish(alice.secret, "Wollsocken")
    first.add_wish(alice.secret, "Fahrrad")

    # A different seed must not matter: the file is the source of truth.
    second = Store.start(NAMES3, seed=999, path=path)

    assert {
        p.key: p.secret for p in second.participants
    } == secrets_before, "links already handed out must keep working across a restart"
    assert {p.key: p.recipient for p in second.participants} == assignment
    assert find(second, "Alice#0").wish_texts == [
        "Wollsocken",
        "Fahrrad",
    ], "order must survive a restart too"
    assert find(second, "Bob#0").wishes == []
    assert find(second, "Carol#0").wishes == []
    # The old links still resolve against the reloaded store.
    assert second.by_secret(secrets_before["Carol#0"]).key == "Carol#0"


def test_reload_with_the_same_names_in_another_order_succeeds(tmp_path):
    path = tmp_path / "wishes.json"
    first = Store.start(["Alice", "Bob", "Bob"], seed=5, path=path)
    bob1 = find(first, "Bob#1")
    first.add_wish(bob1.secret, "Wollsocken")

    second = Store.start(["Bob", "Bob", "Alice"], seed=5, path=path)

    assert find(second, "Bob#1").wish_texts == ["Wollsocken"]
    assert find(second, "Bob#1").secret == bob1.secret
    assert {p.key: p.recipient for p in second.participants} == {
        p.key: p.recipient for p in first.participants
    }


@pytest.mark.parametrize(
    "names",
    [
        ["Alice", "Bob", "Dave"],  # one swapped out
        ["Alice", "Bob"],  # one removed
        ["Alice", "Bob", "Carol", "Dave"],  # one added
        ["Alice", "Bob", "Bob"],  # same size, different multiset
        [],
    ],
)
def test_reload_with_a_different_roster_refuses(tmp_path, names):
    """Silently re-drawing would 404 every link already sent and orphan every
    wish, so this must be a loud error."""
    path = tmp_path / "wishes.json"
    Store.start(NAMES3, seed=5, path=path)
    before = path.read_text(encoding="utf-8")
    with pytest.raises(StateError):
        Store.start(names, seed=5, path=path)
    assert path.read_text(encoding="utf-8") == before, "a refused load must not write"


def test_new_round_discards_the_wishes(tmp_path):
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path)
    old_secrets = {p.secret for p in first.participants}
    first.add_wish(find(first, "Alice#0").secret, "Wollsocken")

    second = Store.start(NAMES3, seed=5, path=path, new_round=True)

    assert all(p.wishes == [] for p in second.participants)
    # Reusing the same seed deliberately reproduces the SAME links: the round is
    # a function of the seed, so --new-round with an explicit --seed resets the
    # wishes without invalidating anything already handed out. Pass a different
    # seed (or omit --seed for a random one) to actually retire the old links.
    assert {p.secret for p in second.participants} == old_secrets
    # And the discard is persisted, not just in memory.
    third = Store.start(NAMES3, seed=5, path=path)
    assert all(p.wishes == [] for p in third.participants)


def test_new_round_with_a_different_seed_retires_the_old_links(tmp_path):
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path)
    old_secrets = {p.secret for p in first.participants}

    second = Store.start(NAMES3, seed=6, path=path, new_round=True)

    assert {p.secret for p in second.participants}.isdisjoint(old_secrets)


def test_new_round_works_when_no_file_exists_yet(tmp_path):
    path = tmp_path / "wishes.json"
    store = Store.start(NAMES3, seed=5, path=path, new_round=True)
    assert path.exists()
    assert len(store.participants) == 3


# -- atomic, 0600 saves ----------------------------------------------------


def test_save_leaves_no_temp_files_and_the_file_is_0600(tmp_path):
    """The state file holds every secret, so it is a credential store."""
    directory = tmp_path / "state"
    path = directory / "wishes.json"
    store = Store.start(NAMES3, seed=5, path=path)
    store.save()
    store.add_wish(store.participants[0].secret, "Wollsocken")

    assert sorted(p.name for p in directory.iterdir()) == ["wishes.json"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_is_readable_json_after_every_write(tmp_path):
    path = tmp_path / "wishes.json"
    store = Store.start(NAMES3, seed=5, path=path)
    for p in store.participants:
        store.add_wish(p.secret, f"wish for {p.key}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["version"] == STATE_VERSION
    stored = {e["key"]: [w["text"] for w in e["wishes"]] for e in raw["participants"]}
    assert stored == {p.key: [f"wish for {p.key}"] for p in store.participants}
    # One object per wish, with an id and a timestamp that round-trips.
    for e in raw["participants"]:
        for w in e["wishes"]:
            assert set(w) == {"id", "text", "added_at"}
            assert datetime.fromisoformat(w["added_at"]).tzinfo is not None


# -- defensive loading -----------------------------------------------------


def good_state():
    """A hand-written, valid current-version state file for the NAMES3 roster.

    The wishes carry ``added_at: None`` -- the shape of a wish with no recorded
    time, which is permanent. The removal tests below build their own stores
    with an injected clock rather than hand-writing timestamps here.
    """
    return {
        "version": STATE_VERSION,
        "roster": list(NAMES3),
        "participants": [
            {
                "key": "Alice#0",
                "name": "Alice",
                "secret": "a" * 15,
                "recipient": "Bob#0",
                "wishes": [],
            },
            {
                "key": "Bob#0",
                "name": "Bob",
                "secret": "b" * 15,
                "recipient": "Carol#0",
                "wishes": [
                    {"id": "WollsockeA", "text": "Wollsocken", "added_at": None},
                    {"id": "FahrradAB1", "text": "Fahrrad", "added_at": None},
                ],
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


def v1_state():
    """The version-1 shape: a ``submitted`` flag beside every wish list."""
    return {
        "version": 1,
        "roster": list(NAMES3),
        "participants": [
            {
                "key": "Alice#0",
                "name": "Alice",
                "secret": "a" * 15,
                "recipient": "Bob#0",
                "submitted": False,
                "wishes": [],
            },
            {
                "key": "Bob#0",
                "name": "Bob",
                "secret": "b" * 15,
                "recipient": "Carol#0",
                "submitted": True,
                "wishes": ["Wollsocken", "Fahrrad"],
            },
            {
                "key": "Carol#0",
                "name": "Carol",
                "secret": "c" * 15,
                "recipient": "Alice#0",
                # Submitted with nothing: under the old model a permanent
                # "no wishes". Now simply an empty, still-growable list.
                "submitted": True,
                "wishes": [],
            },
        ],
    }


def write_state(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_the_hand_written_baseline_loads(tmp_path):
    """Guards the corruption cases below: if this failed they would all pass
    for the wrong reason."""
    path = write_state(tmp_path / "wishes.json", good_state())
    store = Store.start(NAMES3, seed=5, path=path)
    assert find(store, "Bob#0").wish_texts == ["Wollsocken", "Fahrrad"]
    assert find(store, "Carol#0").wishes == []
    assert store.by_secret("a" * 15).key == "Alice#0"


# -- migration from older state files -------------------------------------


def test_every_older_version_is_still_readable():
    assert READABLE_STATE_VERSIONS == {1, 2, 3}
    assert STATE_VERSION == 3


def test_a_version_1_file_migrates_and_keeps_every_wish(tmp_path):
    """Migrating beats refusing: the wishes carry over as they are, and the
    only thing lost is a flag that no longer means anything."""
    path = write_state(tmp_path / "wishes.json", v1_state())
    store = Store.start(NAMES3, seed=5, path=path)

    assert find(store, "Bob#0").wish_texts == ["Wollsocken", "Fahrrad"]
    assert find(store, "Carol#0").wishes == []
    assert find(store, "Alice#0").wishes == []
    # Links handed out under version 1 keep working.
    assert store.by_secret("b" * 15).key == "Bob#0"
    assert not any(hasattr(p, "submitted") for p in store.participants)
    # Every migrated wish got an id, so it can be *named* -- but no timestamp,
    # so it cannot be removed.
    for w in find(store, "Bob#0").wishes:
        assert w.id
        assert w.added_at is None


def test_a_migrated_round_can_still_be_appended_to(tmp_path):
    """Including the participant who was "submitted with no wishes": under the
    old model that was final, and now it simply is not."""
    path = write_state(tmp_path / "wishes.json", v1_state())
    store = Store.start(NAMES3, seed=5, path=path)

    store.add_wish("c" * 15, "Endlich ein Wunsch")
    store.add_wish("b" * 15, "Buch")

    assert find(store, "Carol#0").wish_texts == ["Endlich ein Wunsch"]
    assert find(store, "Bob#0").wish_texts == ["Wollsocken", "Fahrrad", "Buch"]


def test_the_next_save_rewrites_an_old_file_at_the_current_version(tmp_path):
    """The migration happens exactly once: we only ever write STATE_VERSION."""
    path = write_state(tmp_path / "wishes.json", v1_state())
    store = Store.start(NAMES3, seed=5, path=path)
    store.save()

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == STATE_VERSION
    assert all("submitted" not in e for e in raw["participants"])
    bob = next(e for e in raw["participants"] if e["key"] == "Bob#0")["wishes"]
    assert [w["text"] for w in bob] == ["Wollsocken", "Fahrrad"]
    # Still no invented timestamp, so still permanent after the rewrite.
    assert [w["added_at"] for w in bob] == [None, None]
    # And it reloads, with the ids the rewrite assigned.
    again = Store.start(NAMES3, seed=5, path=path)
    assert find(again, "Bob#0").wish_texts == ["Wollsocken", "Fahrrad"]
    assert [w.id for w in find(again, "Bob#0").wishes] == [w["id"] for w in bob]


def test_a_version_1_file_without_submitted_still_loads(tmp_path):
    """The flag is read by nothing, so its absence cannot be an error."""
    data = v1_state()
    for e in data["participants"]:
        del e["submitted"]
    path = write_state(tmp_path / "wishes.json", data)
    store = Store.start(NAMES3, seed=5, path=path)
    assert find(store, "Bob#0").wish_texts == ["Wollsocken", "Fahrrad"]


def test_a_stray_submitted_flag_is_ignored_not_trusted(tmp_path):
    """A hand-edited v2 file with the old flag must not resurrect it."""
    data = good_state()
    data["participants"][0]["submitted"] = "whatever this is"
    path = write_state(tmp_path / "wishes.json", data)
    store = Store.start(NAMES3, seed=5, path=path)
    assert find(store, "Alice#0").wishes == []
    store.add_wish("a" * 15, "Wollsocken")
    assert find(store, "Alice#0").wish_texts == ["Wollsocken"]


def corrupt(mutate):
    data = good_state()
    mutate(data)
    return data


def _drop_version(d):
    del d["version"]


def _bump_version(d):
    d["version"] = STATE_VERSION + 1


def _unreadable_old_version(d):
    d["version"] = 0


def _string_version(d):
    d["version"] = "1"


def _drop_recipient(d):
    del d["participants"][0]["recipient"]


def _drop_key(d):
    del d["participants"][2]["key"]


def _wishes_not_a_list(d):
    d["participants"][1]["wishes"] = "Wollsocken"


def _wishes_not_records_or_strings(d):
    d["participants"][1]["wishes"] = ["Wollsocken", 7]


def _wish_without_text(d):
    d["participants"][1]["wishes"] = [{"id": "abc", "added_at": None}]


def _wish_with_a_naive_timestamp(d):
    # Ambiguous: local or UTC? Never guessed -- guessing could hand somebody a
    # removal they should not have. See models.Wish.
    d["participants"][1]["wishes"] = [
        {"id": "abc", "text": "Wollsocken", "added_at": "2026-11-29T16:04:05"}
    ]


def _wish_with_an_unparseable_timestamp(d):
    d["participants"][1]["wishes"] = [
        {"id": "abc", "text": "Wollsocken", "added_at": "letzten Dienstag"}
    ]


def _wish_with_a_non_base62_id(d):
    d["participants"][1]["wishes"] = [
        {"id": "../../etc/passwd", "text": "Wollsocken", "added_at": None}
    ]


def _two_wishes_with_one_id(d):
    d["participants"][1]["wishes"] = [
        {"id": "abc", "text": "Wollsocken", "added_at": None},
        {"id": "abc", "text": "Fahrrad", "added_at": None},
    ]


def _name_not_a_string(d):
    d["participants"][0]["name"] = 42


def _duplicate_keys(d):
    d["participants"][2]["key"] = "Alice#0"


def _duplicate_secrets(d):
    d["participants"][2]["secret"] = "a" * 15


def _dangling_recipient(d):
    d["participants"][0]["recipient"] = "Nobody#9"


def _empty_secret(d):
    d["participants"][0]["secret"] = ""


def _participants_not_a_list(d):
    d["participants"] = {"Alice#0": {}}


def _roster_not_a_list(d):
    d["roster"] = "Alice Bob Carol"


def _too_few_participants(d):
    del d["participants"][2]


def _participant_not_an_object(d):
    d["participants"][0] = "Alice#0"


@pytest.mark.parametrize(
    "mutate",
    [
        _drop_version,
        _bump_version,
        _unreadable_old_version,
        _string_version,
        _drop_recipient,
        _drop_key,
        _wishes_not_a_list,
        _wishes_not_records_or_strings,
        _wish_without_text,
        _wish_with_a_naive_timestamp,
        _wish_with_an_unparseable_timestamp,
        _wish_with_a_non_base62_id,
        _two_wishes_with_one_id,
        _name_not_a_string,
        _duplicate_keys,
        _duplicate_secrets,
        _dangling_recipient,
        _empty_secret,
        _participants_not_a_list,
        _roster_not_a_list,
        _too_few_participants,
        _participant_not_an_object,
    ],
    ids=lambda f: f.__name__.lstrip("_"),
)
def test_corrupt_state_raises_state_error(tmp_path, mutate):
    path = write_state(tmp_path / "wishes.json", corrupt(mutate))
    with pytest.raises(StateError):
        Store.start(NAMES3, seed=5, path=path)


@pytest.mark.parametrize(
    "blob",
    [
        "",
        "{",
        "not json at all",
        "[]",
        "null",
        '"a string"',
        "123",
    ],
    ids=["empty", "truncated", "garbage", "array", "null", "string", "number"],
)
def test_malformed_json_raises_state_error(tmp_path, blob):
    path = tmp_path / "wishes.json"
    path.write_text(blob, encoding="utf-8")
    with pytest.raises(StateError):
        Store.start(NAMES3, seed=5, path=path)


def test_hand_edited_over_the_cap_is_clamped_not_trusted(tmp_path):
    data = good_state()
    data["participants"][1]["wishes"] = [f"wish {i}" for i in range(MAX_WISHES + 5)]
    path = write_state(tmp_path / "wishes.json", data)
    store = Store.start(NAMES3, seed=5, path=path)
    assert len(find(store, "Bob#0").wishes) <= MAX_WISHES


def test_hand_edited_wishes_are_cleaned_on_load(tmp_path):
    data = good_state()
    data["participants"][1]["wishes"] = ["  Woll    socken  ", "", "u\u0308ber\u202e"]
    path = write_state(tmp_path / "wishes.json", data)
    store = Store.start(NAMES3, seed=5, path=path)
    assert find(store, "Bob#0").wish_texts == ["Woll socken", "\u00fcber"]


def test_hand_edited_over_long_wish_is_never_trusted(tmp_path):
    """Either refuse the file or clamp it -- but an over-long wish must never
    reach the renderer, since the length cap is what keeps a 320px page from
    scrolling sideways."""
    data = good_state()
    data["participants"][1]["wishes"] = ["x" * (MAX_WISH_LEN + 1)]
    path = write_state(tmp_path / "wishes.json", data)
    try:
        store = Store.start(NAMES3, seed=5, path=path)
    except StateError:
        return
    assert all(len(w) <= MAX_WISH_LEN for w in find(store, "Bob#0").wish_texts)


def test_a_fresh_participant_starts_with_an_empty_wish_list():
    p = Participant(key="Bob#0", name="Bob", secret="s" * 15, recipient="Alice#0")
    assert p.wishes == []
    assert not hasattr(p, "submitted"), "there is no submit moment any more"


# -- the removal window ----------------------------------------------------
#
# Every test here winds the clock by hand. Nothing sleeps: a three-hour window
# tested with real time is a test nobody runs, and an untested time rule is a
# time rule that rots.


class Clock:
    """A hand-wound server clock. Always timezone-aware UTC, like the real one."""

    def __init__(self, start=None):
        self.value = start or datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, delta):
        self.value += delta


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def timed_store(clock):
    """A store whose clock the test owns."""
    return Store.start(NAMES3, seed=42, now=clock)


def test_a_fresh_wish_is_removable(timed_store):
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    assert timed_store.is_removable(w)
    assert timed_store.remove_wish(p.secret, w.id) is p
    assert p.wishes == []


def test_a_wish_stays_removable_right_up_to_the_window(timed_store, clock):
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    clock.advance(REMOVAL_WINDOW - timedelta(microseconds=1))
    assert timed_store.is_removable(w)
    timed_store.remove_wish(p.secret, w.id)
    assert p.wishes == []


def test_the_window_edge_is_exclusive(timed_store, clock):
    """At an age of exactly REMOVAL_WINDOW the wish already stays.

    Documented here because it is a choice, not an accident: an exclusive
    bound is the safer of the two to be a microsecond wrong about.
    """
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    clock.advance(REMOVAL_WINDOW)
    assert not timed_store.is_removable(w)
    with pytest.raises(WishNotRemovable):
        timed_store.remove_wish(p.secret, w.id)
    assert p.wish_texts == ["Wollsocken"]


def test_just_past_the_window_the_wish_is_permanent(timed_store, clock):
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    before = snapshot(timed_store)
    clock.advance(REMOVAL_WINDOW + timedelta(seconds=1))
    with pytest.raises(WishNotRemovable):
        timed_store.remove_wish(p.secret, w.id)
    assert snapshot(timed_store) == before, "a refusal must change nothing at all"


def test_the_window_is_measured_per_wish_not_per_list(timed_store, clock):
    p = timed_store.participants[0]
    old = timed_store.add_wish(p.secret, "Wollsocken")
    clock.advance(REMOVAL_WINDOW + timedelta(minutes=1))
    fresh = timed_store.add_wish(p.secret, "Fahrrad")

    assert not timed_store.is_removable(old)
    assert timed_store.is_removable(fresh)
    timed_store.remove_wish(p.secret, fresh.id)
    assert p.wish_texts == ["Wollsocken"]


def test_removing_an_unknown_id_changes_nothing(timed_store):
    p = timed_store.participants[0]
    timed_store.add_wish(p.secret, "Wollsocken")
    before = snapshot(timed_store)
    with pytest.raises(WishNotFound):
        timed_store.remove_wish(p.secret, "nosuchwish")
    assert snapshot(timed_store) == before


def test_removing_with_an_unknown_secret_raises_key_error(timed_store):
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    before = snapshot(timed_store)
    with pytest.raises(KeyError):
        timed_store.remove_wish("nosuchsecret", w.id)
    assert snapshot(timed_store) == before


def test_another_participants_secret_cannot_remove_your_wish(timed_store):
    """The secret scopes the lookup, so an id is only ever searched for on the
    list it was handed out with. Knowing somebody's wish id is not enough."""
    victim, other = timed_store.participants[0], timed_store.participants[1]
    w = timed_store.add_wish(victim.secret, "Wollsocken")
    before = snapshot(timed_store)

    with pytest.raises(WishNotFound):
        timed_store.remove_wish(other.secret, w.id)

    assert snapshot(timed_store) == before
    assert victim.wish_texts == ["Wollsocken"]


def test_removal_leaves_every_other_wish_and_id_untouched(timed_store):
    p = timed_store.participants[0]
    added = [timed_store.add_wish(p.secret, t) for t in ("a", "b", "c", "d")]
    keep = [w for w in added if w.text != "c"]

    timed_store.remove_wish(p.secret, added[2].id)

    assert p.wish_texts == ["a", "b", "d"], "order is preserved around the gap"
    assert [w.id for w in p.wishes] == [w.id for w in keep], "no id was reassigned"
    assert [w.added_at for w in p.wishes] == [w.added_at for w in keep]


def test_an_id_is_never_reused_after_a_removal(timed_store):
    p = timed_store.participants[0]
    seen = set()
    for i in range(10):
        w = timed_store.add_wish(p.secret, f"wish {i}")
        assert w.id not in seen, "a removed wish's id must never come back"
        seen.add(w.id)
        timed_store.remove_wish(p.secret, w.id)
    assert p.wishes == []
    assert len(seen) == 10


def test_removing_the_same_wish_twice_is_not_found_the_second_time(timed_store):
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    timed_store.remove_wish(p.secret, w.id)
    with pytest.raises(WishNotFound):
        timed_store.remove_wish(p.secret, w.id)


def test_two_concurrent_removals_of_one_id_do_not_corrupt_the_list(timed_store):
    """Exactly one removal may win, the rest must say "not found", and the
    other wishes must come out untouched."""
    p = timed_store.participants[0]
    added = [timed_store.add_wish(p.secret, f"wish {i}") for i in range(5)]
    target = added[2]

    start = threading.Barrier(8)
    outcomes: list[str] = []
    errors: list[BaseException] = []
    guard = threading.Lock()

    def worker():
        try:
            start.wait(timeout=5)
            timed_store.remove_wish(p.secret, target.id)
            with guard:
                outcomes.append("removed")
        except WishNotFound:
            with guard:
                outcomes.append("gone")
        except BaseException as exc:  # noqa: BLE001 -- re-raised below
            with guard:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert errors == []
    assert outcomes.count("removed") == 1, "only one caller may remove a wish"
    assert len(outcomes) == 8
    assert p.wish_texts == ["wish 0", "wish 1", "wish 3", "wish 4"]
    assert [w.id for w in p.wishes] == [w.id for w in added if w is not target]


def test_a_removal_survives_a_save_and_load(tmp_path, clock):
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path, now=clock)
    p = first.participants[0]
    keep = first.add_wish(p.secret, "Wollsocken")
    drop = first.add_wish(p.secret, "Fahrrad")
    first.remove_wish(p.secret, drop.id)

    second = Store.start(NAMES3, seed=5, path=path, now=clock)
    reloaded = find(second, p.key)
    assert reloaded.wish_texts == ["Wollsocken"]
    assert [w.id for w in reloaded.wishes] == [keep.id], "the id round-trips"
    assert reloaded.wishes[0].added_at == keep.added_at


def test_a_reloaded_wish_is_still_removable_for_the_rest_of_its_window(tmp_path, clock):
    """A restart must not restart the clock: the window runs from when the
    wish was added, not from when the process started."""
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path, now=clock)
    p = first.participants[0]
    w = first.add_wish(p.secret, "Wollsocken")

    clock.advance(REMOVAL_WINDOW - timedelta(minutes=5))
    second = Store.start(NAMES3, seed=5, path=path, now=clock)
    assert second.is_removable(find(second, p.key).wishes[0])

    clock.advance(timedelta(minutes=10))
    third = Store.start(NAMES3, seed=5, path=path, now=clock)
    with pytest.raises(WishNotRemovable):
        third.remove_wish(p.secret, w.id)
    assert find(third, p.key).wish_texts == ["Wollsocken"]


def test_a_migrated_wish_is_permanent(tmp_path, clock):
    """The conservative migration rule, asserted: a version-1/2 file has no
    timestamps, and a migration must never hand somebody a removal they did
    not have before -- so every restored wish is permanent."""
    path = write_state(tmp_path / "wishes.json", v1_state())
    store = Store.start(NAMES3, seed=5, path=path, now=clock)
    bob = find(store, "Bob#0")

    for w in bob.wishes:
        assert w.added_at is None
        assert not store.is_removable(w)
        with pytest.raises(WishNotRemovable):
            store.remove_wish(bob.secret, w.id)
    assert bob.wish_texts == ["Wollsocken", "Fahrrad"]

    # And it does not become removable by being saved and reloaded either.
    store.save()
    again = Store.start(NAMES3, seed=5, path=path, now=clock)
    assert all(not again.is_removable(w) for w in find(again, "Bob#0").wishes)


def test_a_wish_added_after_a_migration_is_removable(tmp_path, clock):
    """The permanence is a property of the old entries, not of the file."""
    path = write_state(tmp_path / "wishes.json", v1_state())
    store = Store.start(NAMES3, seed=5, path=path, now=clock)
    bob = find(store, "Bob#0")

    fresh = store.add_wish(bob.secret, "Buch")
    assert store.is_removable(fresh)
    store.remove_wish(bob.secret, fresh.id)
    assert bob.wish_texts == ["Wollsocken", "Fahrrad"]


def test_a_timestamp_in_the_future_is_not_removable(timed_store, clock):
    """Only reachable through a hand-edited file or a clock that jumped back.
    A negative age would otherwise read as "younger than three hours"."""
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    clock.advance(-timedelta(hours=1))
    assert not timed_store.is_removable(w)
    with pytest.raises(WishNotRemovable):
        timed_store.remove_wish(p.secret, w.id)
    assert p.wish_texts == ["Wollsocken"]


def test_the_default_clock_is_aware_utc():
    """Production passes no clock at all, so the default has to be right."""
    store = Store.start(NAMES3, seed=1)
    w = store.add_wish(store.participants[0].secret, "Wollsocken")
    assert w.added_at.tzinfo is not None
    assert w.added_at.utcoffset() == timedelta(0)
    assert store.is_removable(w)


def test_removal_frees_a_slot_under_the_cap(timed_store):
    """The cap counts what is on the list, not what was ever added."""
    p = timed_store.participants[0]
    added = [timed_store.add_wish(p.secret, f"wish {i}") for i in range(MAX_WISHES)]
    with pytest.raises(WishLimitReached):
        timed_store.add_wish(p.secret, "one too many")

    timed_store.remove_wish(p.secret, added[0].id)
    timed_store.add_wish(p.secret, "now it fits")
    assert len(p.wishes) == MAX_WISHES
    assert p.wish_texts[-1] == "now it fits"


# -- the countdown the page shows -----------------------------------------


def test_removable_seconds_counts_down_as_the_clock_advances(timed_store, clock):
    """Seconds *remaining*, from the same clock the enforcement reads."""
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    assert timed_store.removable_seconds(w) == int(REMOVAL_WINDOW.total_seconds())

    clock.advance(timedelta(minutes=19))
    assert timed_store.removable_seconds(w) == int(
        (REMOVAL_WINDOW - timedelta(minutes=19)).total_seconds()
    )

    clock.advance(timedelta(minutes=1))
    assert timed_store.removable_seconds(w) == int(
        (REMOVAL_WINDOW - timedelta(minutes=20)).total_seconds()
    )


def test_removable_seconds_shrinks_monotonically_and_never_goes_negative(
    timed_store, clock
):
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    seen = [timed_store.removable_seconds(w)]
    for _ in range(40):
        clock.advance(timedelta(minutes=5))
        left = timed_store.removable_seconds(w)
        assert left >= 0, "a countdown may never run past zero"
        assert left <= seen[-1], "it may only ever shrink"
        seen.append(left)
    assert seen[0] == int(REMOVAL_WINDOW.total_seconds())
    assert seen[-1] == 0, "well past the window it is simply zero"


def test_removable_seconds_is_zero_exactly_when_it_is_not_removable(timed_store, clock):
    """One fact, two shapes: they must never disagree, or the page would show a
    countdown beside no button, or a button beside no countdown."""
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    for _ in range(14):
        assert timed_store.is_removable(w) == (timed_store.removable_seconds(w) > 0)
        clock.advance(REMOVAL_WINDOW / 13)


def test_removable_seconds_is_zero_for_a_permanent_wish(tmp_path, clock):
    """A wish migrated from an older state file has no timestamp, so there is
    nothing to count down and nothing to invent."""
    path = write_state(tmp_path / "wishes.json", v1_state())
    store = Store.start(NAMES3, seed=5, path=path, now=clock)
    for w in find(store, "Bob#0").wishes:
        assert w.added_at is None
        assert store.removable_seconds(w) == 0


def test_removable_seconds_is_zero_for_a_future_timestamp(timed_store, clock):
    p = timed_store.participants[0]
    w = timed_store.add_wish(p.secret, "Wollsocken")
    clock.advance(-timedelta(hours=1))
    assert timed_store.removable_seconds(w) == 0


def test_the_view_reports_the_countdown_it_computed(timed_store, clock):
    p = timed_store.participants[0]
    timed_store.add_wish(p.secret, "Wollsocken")
    clock.advance(timedelta(hours=1))
    timed_store.add_wish(p.secret, "Fahrrad")

    shown = timed_store.own_view(p).wishes
    assert [w.removable for w in shown] == [True, True]
    assert [w.removable_seconds for w in shown] == [
        timed_store.removable_seconds(w) for w in p.wishes
    ]
    assert shown[0].removable_seconds < shown[1].removable_seconds
