"""Secret Santa: assigns santas and serves each one a private wishlist link.

Deliberately import-light: importing this package must never parse argv, read a
state file or bind a socket. ``secretsanta.cli`` owns all of that, and
``secretsanta.api.create_app(store)`` takes its store as an argument -- which is
what makes the app importable (and testable) at all, unlike the single-file
Flask version it replaces, whose ``argparse.parse_args()`` ran at import time.
"""

__version__ = "1.1"

__all__ = ["__version__"]
