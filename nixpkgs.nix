# Resolve nixpkgs from devenv.lock, so the lockfile is the single pin and nothing
# in this repository ever reads the ambient <nixpkgs> channel.
#
# `narHash` in a v7 lock is the NAR hash of the unpacked tree, which is exactly
# what fetchTarball's `sha256` expects -- the same trick flake-compat uses.
let
  lock = builtins.fromJSON (builtins.readFile ./devenv.lock);
  nixpkgs = lock.nodes.nixpkgs.locked;
in
builtins.fetchTarball {
  url = "https://github.com/${nixpkgs.owner}/${nixpkgs.repo}/archive/${nixpkgs.rev}.tar.gz";
  sha256 = nixpkgs.narHash;
}
