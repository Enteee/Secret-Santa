"""Unit tests for secretsanta.state."""

import json
import stat
import string

import pytest

from secretsanta.models import MAX_WISHES, MAX_WISH_LEN
from secretsanta.state import (
    STATE_VERSION,
    AlreadySubmitted,
    Participant,
    StateError,
    Store,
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
        assert (view.name, view.submitted, view.wishes) == (p.name, p.submitted, [])
    assert store.by_secret("nope") is None
    assert store.by_secret("") is None


def test_view_does_not_alias_the_stored_wish_list(store):
    p = store.participants[0]
    store.submit(p.secret, ["Wollsocken"])
    view = store.view(p)
    view.wishes.append("Fahrrad")
    assert p.wishes == ["Wollsocken"]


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

    dup_store.submit(bob0.secret, ["Wollsocken"])

    assert (bob0.submitted, bob0.wishes) == (True, ["Wollsocken"])
    assert (bob1.submitted, bob1.wishes) == (False, [])
    assert dup_store.by_secret(bob1.secret) is bob1
    assert dup_store.by_secret(bob0.secret) is bob0


def test_recipient_is_a_key_so_the_right_bob_receives(dup_store):
    for p in dup_store.participants:
        assert "#" in p.recipient
        assert dup_store.recipient_of(p).key == p.recipient


# -- submit ----------------------------------------------------------------


def test_submit_locks_and_stores(store):
    p = store.participants[0]
    returned = store.submit(p.secret, ["Wollsocken", "Fahrrad"])
    assert returned is p
    assert p.submitted is True
    assert p.wishes == ["Wollsocken", "Fahrrad"]


def test_submitting_nothing_is_valid_and_still_locks(store):
    """ "Submitted, no wishes" must be distinguishable from "not submitted"."""
    p = store.participants[0]
    assert (p.submitted, p.wishes) == (False, [])
    store.submit(p.secret, [])
    assert p.submitted is True and p.wishes == []
    with pytest.raises(AlreadySubmitted):
        store.submit(p.secret, ["too late"])
    assert p.wishes == []


def test_second_submit_raises_and_changes_nothing(store):
    p = store.participants[0]
    store.submit(p.secret, ["Wollsocken"])
    with pytest.raises(AlreadySubmitted):
        store.submit(p.secret, ["Fahrrad", "Buch"])
    assert p.wishes == ["Wollsocken"]
    assert p.submitted is True


def test_submit_with_an_unknown_secret_raises_key_error(store):
    before = snapshot(store)
    with pytest.raises(KeyError):
        store.submit("nosuchsecret", ["Wollsocken"])
    assert snapshot(store) == before


def test_submit_does_not_alias_the_caller_list(store):
    p = store.participants[0]
    mine = ["Wollsocken"]
    store.submit(p.secret, mine)
    mine.append("Fahrrad")
    assert p.wishes == ["Wollsocken"]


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


def test_reload_preserves_secrets_submitted_and_wishes(tmp_path):
    path = tmp_path / "wishes.json"
    first = Store.start(NAMES3, seed=5, path=path)
    secrets_before = {p.key: p.secret for p in first.participants}
    assignment = {p.key: p.recipient for p in first.participants}

    alice = find(first, "Alice#0")
    bob = find(first, "Bob#0")
    first.submit(alice.secret, ["Wollsocken", "Fahrrad"])
    first.submit(bob.secret, [])

    # A different seed must not matter: the file is the source of truth.
    second = Store.start(NAMES3, seed=999, path=path)

    assert {
        p.key: p.secret for p in second.participants
    } == secrets_before, "links already handed out must keep working across a restart"
    assert {p.key: p.recipient for p in second.participants} == assignment
    assert (find(second, "Alice#0").submitted, find(second, "Alice#0").wishes) == (
        True,
        ["Wollsocken", "Fahrrad"],
    )
    assert (find(second, "Bob#0").submitted, find(second, "Bob#0").wishes) == (True, [])
    assert (find(second, "Carol#0").submitted, find(second, "Carol#0").wishes) == (
        False,
        [],
    )
    # The old links still resolve against the reloaded store.
    assert second.by_secret(secrets_before["Carol#0"]).key == "Carol#0"


def test_reload_with_the_same_names_in_another_order_succeeds(tmp_path):
    path = tmp_path / "wishes.json"
    first = Store.start(["Alice", "Bob", "Bob"], seed=5, path=path)
    bob1 = find(first, "Bob#1")
    first.submit(bob1.secret, ["Wollsocken"])

    second = Store.start(["Bob", "Bob", "Alice"], seed=5, path=path)

    assert find(second, "Bob#1").wishes == ["Wollsocken"]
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
    first.submit(find(first, "Alice#0").secret, ["Wollsocken"])

    second = Store.start(NAMES3, seed=5, path=path, new_round=True)

    assert all(p.submitted is False for p in second.participants)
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
    store.submit(store.participants[0].secret, ["Wollsocken"])

    assert sorted(p.name for p in directory.iterdir()) == ["wishes.json"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_is_readable_json_after_every_write(tmp_path):
    path = tmp_path / "wishes.json"
    store = Store.start(NAMES3, seed=5, path=path)
    for p in store.participants:
        store.submit(p.secret, [f"wish for {p.key}"])
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["version"] == STATE_VERSION
    stored = {e["key"]: e["wishes"] for e in raw["participants"]}
    assert stored == {p.key: [f"wish for {p.key}"] for p in store.participants}


# -- defensive loading -----------------------------------------------------


def good_state():
    """A hand-written, valid state file for the NAMES3 roster."""
    return {
        "version": STATE_VERSION,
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
                "wishes": ["Wollsocken"],
            },
            {
                "key": "Carol#0",
                "name": "Carol",
                "secret": "c" * 15,
                "recipient": "Alice#0",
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
    assert find(store, "Bob#0").wishes == ["Wollsocken"]
    assert find(store, "Carol#0").submitted is True
    assert find(store, "Carol#0").wishes == []
    assert store.by_secret("a" * 15).key == "Alice#0"


def corrupt(mutate):
    data = good_state()
    mutate(data)
    return data


def _drop_version(d):
    del d["version"]


def _bump_version(d):
    d["version"] = STATE_VERSION + 1


def _string_version(d):
    d["version"] = "1"


def _drop_recipient(d):
    del d["participants"][0]["recipient"]


def _drop_submitted(d):
    del d["participants"][1]["submitted"]


def _drop_key(d):
    del d["participants"][2]["key"]


def _wishes_not_a_list(d):
    d["participants"][1]["wishes"] = "Wollsocken"


def _wishes_not_strings(d):
    d["participants"][1]["wishes"] = ["Wollsocken", 7]


def _submitted_not_a_bool(d):
    d["participants"][0]["submitted"] = "yes"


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
        _string_version,
        _drop_recipient,
        _drop_submitted,
        _drop_key,
        _wishes_not_a_list,
        _wishes_not_strings,
        _submitted_not_a_bool,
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


def test_hand_edited_fourth_wish_is_clamped_not_trusted(tmp_path):
    data = good_state()
    data["participants"][1]["wishes"] = ["one", "two", "three", "four"]
    path = write_state(tmp_path / "wishes.json", data)
    store = Store.start(NAMES3, seed=5, path=path)
    assert len(find(store, "Bob#0").wishes) <= MAX_WISHES


def test_hand_edited_wishes_are_cleaned_on_load(tmp_path):
    data = good_state()
    data["participants"][1]["wishes"] = ["  Woll    socken  ", "", "u\u0308ber\u202e"]
    path = write_state(tmp_path / "wishes.json", data)
    store = Store.start(NAMES3, seed=5, path=path)
    assert find(store, "Bob#0").wishes == ["Woll socken", "\u00fcber"]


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
    assert all(len(w) <= MAX_WISH_LEN for w in find(store, "Bob#0").wishes)


def test_participant_defaults_match_the_never_submitted_state():
    p = Participant(key="Bob#0", name="Bob", secret="s" * 15, recipient="Alice#0")
    assert p.submitted is False
    assert p.wishes == []
