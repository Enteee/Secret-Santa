# Entry point for `nix-build`. nixpkgs defaults to the rev locked in devenv.lock
# rather than to the ambient channel, so a build here matches `devenv shell`.
{ nixpkgs ? import ./nixpkgs.nix
, pkgs ? import nixpkgs { }
}:
pkgs.callPackage ./derivation.nix { }
