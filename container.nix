# OCI image built by Nix, from the same pinned nixpkgs as everything else.
#
# `nix-build container.nix` produces a tarball to `docker load`. Nothing is
# fetched or compiled inside a container: the image is just the runtime closure
# of the package, so there is no Nix daemon, no store of build dependencies and
# no network access during the build. This replaced a Dockerfile that built
# `FROM nixos/nix`, which produced a 1.56 GB image against this one's 257 MB.
#
# Build it from a devenv shell with `container-load`, which loads the result
# into Docker in one step.
{
  nixpkgs ? import ./nixpkgs.nix,
  pkgs ? import nixpkgs { },
  secret-santa ? pkgs.callPackage ./derivation.nix { },
}:
pkgs.dockerTools.buildLayeredImage {
  name = "secret-santa";
  tag = "latest";

  # busybox is not needed to run the app, only to `docker exec ... sh` into a
  # live container. That is worth a couple of megabytes on the evening the
  # thing misbehaves.
  contents = [
    secret-santa
    pkgs.busybox
  ];

  # No Entrypoint, and PATH set, so `docker run <image> secretsanta --port ...`
  # resolves the binary off PATH -- which is the form run.sh uses.
  config = {
    Cmd = [ "secretsanta" ];
    # HOME is set because run.sh passes `--user <uid>:<gid>`, and that uid has no
    # /etc/passwd entry here -- anything calling expanduser("~") would otherwise
    # fail. /tmp is the only writable directory in the image.
    Env = [
      "PATH=/bin"
      "HOME=/tmp"
    ];
    # Documentation only; run.sh publishes the port explicitly.
    ExposedPorts = {
      "42418/tcp" = { };
    };
    Labels = {
      "org.opencontainers.image.title" = "secret-santa";
      "org.opencontainers.image.description" =
        secret-santa.meta.description or "Secret Santa";
      "org.opencontainers.image.version" = secret-santa.version;
    };
  };

  # The self-signed-certificate fallback writes to a temp directory, and a
  # from-scratch image has no /tmp at all. Harmless when --tls-cert/--tls-key
  # are passed (as run.sh does), fatal without them.
  extraCommands = ''
    mkdir -p tmp
    chmod 1777 tmp
  '';
}
