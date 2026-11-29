"""Command line entry point: parse argv, start the round, serve it over TLS.

Argparse deliberately runs inside :func:`build_parser` / :func:`main` and never
at import time. The single-file predecessor called ``parse_args()`` at module
level, which made the module impossible to import -- no tests, no
``create_app`` without a fake ``sys.argv``.

Everything a terminal user or operator sees here is English; only the rendered
HTML pages are German.
"""

import argparse
import datetime
import ipaddress
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path

from .api import create_app
from .state import StateError, Store, state_path_for

#: Minimum roster size. With one name the only possible assignment is that
#: person giving to themselves, which is not a secret santa round at all.
MIN_SANTAS = 2


def build_parser() -> argparse.ArgumentParser:
    """The CLI. Flags are kept compatible with the Flask version."""
    parser = argparse.ArgumentParser(
        prog="secretsanta",
        description="Secret Santa: assign santas and serve each one a private link.",
    )

    parser.add_argument(
        "santas",
        type=str,
        nargs="+",
        help="People participating in the secret santa scheme",
    )

    parser.add_argument(
        "--print_host",
        type=str,
        default="localhost",
        help="Hostname to use in the printed links (default: localhost)",
    )

    parser.add_argument(
        "--port", type=int, default=80, help="Port to run webserver on (default: 80)"
    )

    parser.add_argument(
        "--tls-cert",
        type=str,
        default=None,
        help="TLS certificate path. Without both --tls-cert and --tls-key, a "
        "self-signed certificate is generated at startup.",
    )

    parser.add_argument(
        "--tls-key",
        type=str,
        default=None,
        help="TLS key path. Without both --tls-cert and --tls-key, a "
        "self-signed certificate is generated at startup.",
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=secrets.randbits(128),
        help="Fixes the whole round: the same seed and the same participants "
        "reproduce the same assignment AND the same links, whatever order the "
        "names are given in. Defaults to 128 fresh random bits. MASTER SECRET: "
        "anyone who learns the seed can derive every participant's link, so "
        "treat it as sensitive as the links themselves. Note that a seed cannot "
        "restore wishes that were added -- only --state-dir does that.",
    )

    parser.add_argument(
        "--state-dir",
        type=str,
        default=None,
        help="Directory holding one state file per seed (round-<seed>.json): "
        "assignment, secrets and the wishes added so far. Without it the round is "
        "ephemeral. A run without --seed starts a fresh round; re-running with "
        "a seed resumes that round.",
    )

    parser.add_argument(
        "--new-round",
        action="store_true",
        help="Discard this seed's stored round and draw it again, deleting "
        "every wish already added. Note it only invalidates the links "
        "already handed out if the seed also changes, since the seed fixes "
        "the round.",
    )

    return parser


def _self_signed(directory: Path, hosts: list[str]) -> tuple[str, str]:
    """Mint a throwaway self-signed certificate into ``directory``.

    Flask's ``ssl_context="adhoc"`` did this via Werkzeug; uvicorn only takes
    file paths, so we generate the pair ourselves with ``cryptography`` (already
    a dependency, for no new closure cost) and hand over the paths. This keeps
    the old behaviour that there is no plaintext HTTP mode at all.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])],
    )

    alt_names: list[x509.GeneralName] = []
    for host in dict.fromkeys(hosts + ["localhost"]):
        try:
            alt_names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            alt_names.append(x509.DNSName(host))
    for literal in ("127.0.0.1", "::1"):
        candidate = x509.IPAddress(ipaddress.ip_address(literal))
        if candidate not in alt_names:
            alt_names.append(candidate)

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )

    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"
    # The key is a credential: create it 0600 ourselves rather than trusting the
    # umask. The directory is already 0700 (mkdtemp).
    with os.fdopen(
        os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
    ) as fh:
        fh.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(cert_path), str(key_path)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if len(args.santas) < MIN_SANTAS:
        print(
            f"error: need at least {MIN_SANTAS} participants; with one name the "
            "only possible assignment is that person giving to themselves.",
            file=sys.stderr,
        )
        return 2

    # One state file per seed, so a run without --seed never adopts an earlier
    # round: a fresh random seed names a file that does not exist yet.
    state_path = (
        state_path_for(Path(args.state_dir), args.seed) if args.state_dir else None
    )

    try:
        store = Store.start(
            names=list(args.santas),
            seed=args.seed,
            path=state_path,
            new_round=args.new_round,
        )
    except StateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    duplicates = store.duplicate_names()
    if duplicates:
        print(
            "warning: duplicate names in the roster: "
            + ", ".join(duplicates)
            + " -- the link list below carries identical labels, so match them "
            "by position in the order you typed them.",
            file=sys.stderr,
        )

    # Labelled, not bare: the seed now derives every link, so an operator who
    # pastes this line into a chat has leaked the whole round.
    print(f"Seed (MASTER SECRET -- derives every link below): {args.seed}")
    if state_path is not None:
        print(f"State file: {state_path}")
    for line in store.links(args.print_host, args.port):
        print(line)
    # uvicorn.run() blocks forever, and stdout is block-buffered whenever it is
    # not a tty -- so without this flush the link list would sit invisible in
    # the buffer for the whole party when stdout is a pipe or `docker logs`.
    sys.stdout.flush()

    tmp_dir: str | None = None
    if args.tls_cert and args.tls_key:
        cert_file, key_file = args.tls_cert, args.tls_key
    else:
        # No plaintext HTTP mode, by design -- so if no certificate was given we
        # mint one instead of falling back to http://.
        tmp_dir = tempfile.mkdtemp(prefix="secretsanta-tls-")
        cert_file, key_file = _self_signed(Path(tmp_dir), [args.print_host])
        print(
            "warning: no --tls-cert/--tls-key given, so a self-signed "
            "certificate was generated for this run. Browsers will show a "
            "security warning, and teaching participants to click through one "
            "is a bad habit -- use a real certificate when this is reachable "
            "from the internet.",
            file=sys.stderr,
        )

    try:
        import uvicorn

        uvicorn.run(
            create_app(store),
            host="0.0.0.0",
            port=args.port,
            ssl_certfile=cert_file,
            ssl_keyfile=key_file,
        )
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        pass
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return 0
