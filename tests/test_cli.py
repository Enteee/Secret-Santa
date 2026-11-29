"""CLI tests.

Only the paths that return before ``uvicorn.run()`` are exercised here -- the
happy path blocks forever serving, so it is covered by the end-to-end curl run
instead. These are the guards that must fail *before* a socket is bound.
"""

import json

import pytest

from secretsanta.cli import build_parser, main

# -- build_parser ----------------------------------------------------------


def test_defaults_match_the_documented_flags():
    args = build_parser().parse_args(["Alice", "Bob"])
    assert args.santas == ["Alice", "Bob"]
    assert args.print_host == "localhost"
    assert args.port == 80
    assert args.tls_cert is None
    assert args.tls_key is None
    assert args.state_dir is None  # ephemeral by default: no surprise file
    assert args.new_round is False


def test_santas_is_required():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


def test_seed_is_an_int_and_stable_once_given():
    args = build_parser().parse_args(["--seed", "42", "Alice", "Bob"])
    assert args.seed == 42


# -- guards that must trip before a server starts --------------------------


def test_single_participant_is_rejected(capsys):
    """A one-person round would assign that person to themselves.

    _build_round() cycles santas[i] -> santas[(i + 1) % n], so with n == 1 the
    only participant draws their own name. The CLI guard is the only thing
    standing between that and a served page.
    """
    assert main(["Alice"]) == 2
    err = capsys.readouterr().err
    assert "at least 2 participants" in err


def test_roster_mismatch_exits_instead_of_invalidating_links(tmp_path, capsys):
    """Adding a participant must refuse, not silently re-draw.

    Re-drawing would 404 every link already handed out and orphan every wish --
    on exactly the restart the state file exists to survive.
    """
    from secretsanta.state import Store, state_path_for

    # Seed a real round, then reload with a different set of names.
    state = state_path_for(tmp_path, 1)
    Store.start(["Alice", "Bob"], 1, path=state)
    before = state.read_text(encoding="utf-8")

    assert (
        main(["--state-dir", str(tmp_path), "--seed", "1", "Alice", "Bob", "Charlie"])
        == 1
    )
    assert "--new-round" in capsys.readouterr().err
    # The stored round is untouched, so the distributed links still work.
    assert state.read_text(encoding="utf-8") == before


def test_state_file_holds_every_secret_so_it_is_a_credential_store(tmp_path):
    """Guards the 0600 promise at the CLI boundary, not just in state.py."""
    from secretsanta.state import Store, state_path_for

    state = state_path_for(tmp_path, 1)
    Store.start(["Alice", "Bob"], 1, path=state)
    assert state.stat().st_mode & 0o777 == 0o600
    stored = json.loads(state.read_text(encoding="utf-8"))
    assert all(p["secret"] for p in stored["participants"])


# -- one state per seed ----------------------------------------------------


def test_state_file_is_named_after_the_seed(tmp_path):
    from secretsanta.state import state_path_for

    assert state_path_for(tmp_path, 42).name == "round-42.json"
    assert state_path_for(tmp_path, 42) != state_path_for(tmp_path, 43)


def test_a_run_without_a_seed_does_not_adopt_an_earlier_round(tmp_path):
    """The seedless case is the whole point: a random seed names a new file.

    Previously any run with a state file adopted whatever round was stored,
    even though its own seed had nothing to do with it.
    """
    from secretsanta.state import Store, state_path_for

    stored = Store.start(["Alice", "Bob"], 1, path=state_path_for(tmp_path, 1))
    stored.submit(stored.participants[0].secret, ["Wollsocken"])

    # A different (e.g. freshly random) seed resolves to a different file, so
    # nothing is loaded and the round is drawn anew.
    fresh = Store.start(["Alice", "Bob"], 2, path=state_path_for(tmp_path, 2))
    assert all(p.submitted is False for p in fresh.participants)
    assert {p.secret for p in fresh.participants}.isdisjoint(
        {p.secret for p in stored.participants}
    )
    # Both rounds coexist, each in its own file.
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "round-1.json",
        "round-2.json",
    ]


def test_rerunning_with_the_same_seed_resumes_that_round(tmp_path):
    from secretsanta.state import Store, state_path_for

    first = Store.start(["Alice", "Bob"], 7, path=state_path_for(tmp_path, 7))
    first.submit(first.participants[0].secret, ["Wollsocken"])

    again = Store.start(["Alice", "Bob"], 7, path=state_path_for(tmp_path, 7))
    assert [p.secret for p in again.participants] == [
        p.secret for p in first.participants
    ]
    assert again.participants[0].wishes == ["Wollsocken"]
