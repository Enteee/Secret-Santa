#!/usr/bin/env bash
set -exuo pipefail

SCRIPT_DIR="$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"

PORT="${PORT:-42418}"

TLS_KEY="${TLS_KEY:-./key.pem}"
if [ ! -f "${TLS_KEY}" ]; then
  1>&2 echo "TLS_KEY (= '${TLS_KEY}') is not a file"
  exit 1
fi

TLS_CERT="${TLS_CERT:-./cert.pem}"
TLS_CERT=$(realpath "${TLS_CERT}")
if [ ! -f "${TLS_CERT}" ]; then
  1>&2 echo "TLS_CERT (= '${TLS_CERT}') is not a file"
  exit 1
fi

# A *directory*, deliberately: the state file is replaced via os.replace(), and
# renaming over a bind-mounted file fails with EBUSY. Mounting the directory lets
# the rename happen inside it.
STATE_DIR="${STATE_DIR:-./state}"
mkdir -p "${STATE_DIR}"
STATE_DIR=$(realpath "${STATE_DIR}")

# The container runs as the invoking user (see --user below), so the state
# directory has to be writable by them. Checked here rather than letting the
# container fail, because a directory left root-owned by an older version of
# this script is the likely cause and the fix is not obvious.
if [ ! -w "${STATE_DIR}" ]; then
  1>&2 echo "state directory '${STATE_DIR}' is not writable by $(id -un)."
  1>&2 echo "If an earlier run created it as root, take it back with:"
  1>&2 echo "  sudo chown -R \"$(id -u):$(id -g)\" '${STATE_DIR}'"
  exit 1
fi

# Built by Nix (container.nix), not by a Dockerfile: the image is just the
# runtime closure, so it is ~6x smaller and nothing is compiled in a container.
#
# Built through devenv rather than `nix-build container.nix` on purpose. devenv
# holds its nixpkgs in the devenv profile, which is a GC root; a bare
# builtins.fetchTarball result is not, so on a machine under disk pressure
# (nix's min-free auto-GC) it can be collected mid-build. Going through devenv
# also means one nixpkgs instance instead of two, so the image is not built
# twice. Without devenv: nix-build container.nix && docker load -i result.
IMAGE_TAR="$(cd "${SCRIPT_DIR}" && devenv build outputs.container \
  | grep -oE '/nix/store/[^"]+')"
if [ -z "${IMAGE_TAR}" ]; then
  1>&2 echo "devenv build outputs.container produced no store path"
  exit 1
fi
IMAGE="$(docker load -i "${IMAGE_TAR}" | sed -n 's/^Loaded image: //p' | head -1)"
if [ -z "${IMAGE}" ]; then
  1>&2 echo "could not determine the loaded image name"
  exit 1
fi


# --user: without it the container runs as root and every file it writes into
# the mounted state directory is root-owned on the host, so wishes.json cannot
# be read or deleted without sudo. Running as the invoking user keeps ownership
# sane; nothing here needs root, since the port is unprivileged.
docker run \
  --user "$(id -u):$(id -g)" \
  --volume "$(realpath "${TLS_CERT}"):/cert:ro" \
  --volume "$(realpath "${TLS_KEY}"):/key:ro" \
  --volume "${STATE_DIR}:/state" \
  -p "${PORT}:${PORT}" \
  "${IMAGE}" \
    "secretsanta" \
      --port "${PORT}" \
      --tls-cert "/cert" \
      --tls-key "/key" \
      --state-file "/state/wishes.json" \
      "$@"
