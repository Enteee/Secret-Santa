FROM nixos/nix

# No nix-channel: devenv.lock is the only nixpkgs pin in this repository and
# nixpkgs.nix resolves it, so the image builds against the exact same rev the
# dev shell uses.
COPY *.nix *.py devenv.lock /secret-santa/
COPY secretsanta/ /secret-santa/secretsanta/

RUN set -exuo pipefail \
  && nix-env -i $(nix-build /secret-santa)
