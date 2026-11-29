"""Shared fixtures.

Deliberately imports only ``secretsanta.state`` / ``secretsanta.models`` -- the
API fixtures live in ``test_api.py`` so that a missing or broken ``api.py``
cannot stop ``test_models.py`` / ``test_state.py`` from being collected.
"""

import pytest

from secretsanta.state import Store

NAMES3 = ["Alice", "Bob", "Carol"]
NAMES4 = ["Alice", "Bob", "Carol", "Dave"]


@pytest.fixture
def store():
    """Standard ephemeral 3-person store (no state file)."""
    return Store.start(NAMES3, seed=42)


@pytest.fixture
def store4():
    """4-person store: a single cycle long enough that four distinct roles
    (giver, recipient, and a second disjoint giver/recipient pair) exist."""
    return Store.start(NAMES4, seed=42)


@pytest.fixture
def dup_store():
    """Two people called Bob -- the case the ``name#n`` key scheme exists for."""
    return Store.start(["Bob", "Alice", "Bob"], seed=42)


def snapshot(store):
    """Everything about the round that a request must not be able to change."""
    return [
        (p.key, p.name, p.secret, p.recipient, p.submitted, tuple(p.wishes))
        for p in store.participants
    ]


def walk_cycle(store, start=None):
    """Follow the assignment cycle: ``[a, recipient_of(a), ...]``, one entry per
    participant."""
    p = start or store.participants[0]
    out = [p]
    while len(out) < len(store.participants):
        p = store.recipient_of(p)
        out.append(p)
    return out
