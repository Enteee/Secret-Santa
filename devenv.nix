{ pkgs, ... }:

let
  # devenv's own pinned pkgs -- NOT `import <nixpkgs> {}`, so the package we build
  # here is the same one `nix-build` produces.
  secret-santa = pkgs.callPackage ./derivation.nix { };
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
    ]))
    # The repo is black-formatted; see the "format code with black" commit.
    pkgs.black
  ];

  scripts = {
    # Run the server straight from the working tree.
    santa.exec = ''exec python -m secretsanta "$@"'';
    fmt.exec = ''exec black "$DEVENV_ROOT"'';
    test.exec = ''exec pytest "$DEVENV_ROOT" "$@"'';
  };

  enterShell = ''
    echo "secret-santa: 'santa Alice Bob Charlie' to serve, 'test' to test, 'fmt' to format"
  '';

  # `devenv build outputs.secret-santa` builds the installable package -- the
  # same derivation the Dockerfile installs via nix-build.
  outputs = { inherit secret-santa; };
}
