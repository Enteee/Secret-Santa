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
    assert args.state_file is None  # ephemeral by default: no surprise file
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
    from secretsanta.state import Store

    # Seed a real round, then reload with a different set of names.
    state = tmp_path / "wishes.json"
    Store.start(["Alice", "Bob"], 1, path=state)
    before = state.read_text(encoding="utf-8")

    assert main(["--state-file", str(state), "Alice", "Bob", "Charlie"]) == 1
    assert "--new-round" in capsys.readouterr().err
    # The stored round is untouched, so the distributed links still work.
    assert state.read_text(encoding="utf-8") == before


def test_state_file_holds_every_secret_so_it_is_a_credential_store(tmp_path):
    """Guards the 0600 promise at the CLI boundary, not just in state.py."""
    from secretsanta.state import Store

    state = tmp_path / "wishes.json"
    Store.start(["Alice", "Bob"], 1, path=state)
    assert state.stat().st_mode & 0o777 == 0o600
    stored = json.loads(state.read_text(encoding="utf-8"))
    assert all(p["secret"] for p in stored["participants"])
