{ pkgs, ... }:

let
  # devenv's own pinned pkgs -- NOT `import <nixpkgs> {}`, so the package we build
  # here is the same one `nix-build` produces.
  secret-santa = pkgs.callPackage ./derivation.nix { };
  container = import ./container.nix { inherit pkgs secret-santa; };
in
{
  name = "secret-santa";

  packages = [
    (pkgs.python3.withPackages (ps: with ps; [
      # Runtime dependencies, kept in step with derivation.nix.
      fastapi
      uvicorn
      pydantic
      jinja2
      python-multipart
      cryptography
      # Dev-only.
      httpx # FastAPI's TestClient transport
      pytest
      ipdb
      # Visual verification: inspecting rendered HTML as a string cannot catch
      # "the santa flies backwards". Dev-only -- deliberately NOT in
      # derivation.nix, so it stays out of the package and the container.
      playwright
    ]))
    # The repo is black-formatted; see the "format code with black" commit.
    pkgs.black
  ];

  # Nixpkgs ships the browsers separately from the Python package, and
  # playwright must be told where they are instead of downloading them.
  env.PLAYWRIGHT_BROWSERS_PATH = "${pkgs.playwright-driver.browsers}";
  env.PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = "true";

  scripts = {
    # Run the server straight from the working tree.
    santa.exec = ''exec python -m secretsanta "$@"'';
    fmt.exec = ''exec black "$DEVENV_ROOT"'';
    test.exec = ''exec pytest "$DEVENV_ROOT" "$@"'';
    # Build the OCI image with Nix and load it into Docker. Shelling out to
    # nix-build rather than interpolating the image derivation keeps it out of
    # the shell's own closure -- otherwise entering the shell would build it.
    container-load.exec = ''
      set -euo pipefail
      image=$(nix-build "$DEVENV_ROOT/container.nix" --no-out-link)
      exec docker load -i "$image"
    '';
  };

  enterShell = ''
    echo "secret-santa: 'santa Alice Bob Charlie' to serve, 'test' to test, 'fmt' to format"
  '';

  # `devenv build outputs.secret-santa` builds the installable package -- the
  # same derivation the container image and run.sh use.
  # `devenv build outputs.container` builds the OCI image; `container-load`
  # also loads it into Docker.
  outputs = { inherit secret-santa container; };
}
