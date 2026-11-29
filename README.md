# Secret Santa

This Secret Santa tool assigns each participant a gift recipient and provides them with a unique link to view their assignment. You can run it locally, through Docker using the provided `run.sh` script, or set up a reproducible development environment with [`devenv`](https://devenv.sh).

## Features

- Randomly assigns each participant a recipient, ensuring everyone gives and receives a gift.
- Generates unique, secret links for participants to view their assignment.
- Christmas-themed, mobile-first pages, built for phones.
- Background music that starts quietly, with a mute button, and a santa on a sledge
  flying a different path across the page each time.
- Each participant builds a wishlist by adding wishes over time, shown only to their
  Secret Santa, and appearing on their page live without a reload.
- Assignments and wishlists optionally persist to disk, so a restart keeps every link working.
- Self-documenting HTTP API with Swagger UI at `/docs`.
- Supports HTTPS for secure link sharing.

## Requirements

- **Python 3.11+**
- **FastAPI**, **Pydantic**, **uvicorn**, **Jinja2**, **python-multipart**, **cryptography**
- **Docker** and **[devenv](https://devenv.sh)** (if using `run.sh`: the container image is built by Nix through devenv, not from a Dockerfile)
- **[devenv](https://devenv.sh)** (optional, for a reproducible development environment)

The `devenv` shell below provides all of these. Otherwise:
```bash
pip install fastapi uvicorn pydantic jinja2 python-multipart cryptography
```

### Optional Tools for Development

This project offers a reproducible development environment using [`devenv`](https://devenv.sh), described in `devenv.nix`. Dependencies are managed automatically, making setup simple and consistent.

1. **Install** [`devenv`](https://devenv.sh/getting-started/).
2. Run `devenv shell` in the project directory to get a shell with Python, Flask, `cryptography`, `ipdb` and `black` on `PATH`.

The shell provides two helpers:

- `santa [options] santas...` - run the server straight from the working tree.
- `test` - run the test suite with `pytest`.
- `fmt` - format the project with `black`.

Exact dependency versions are pinned in `devenv.lock`, so everyone gets the same environment; run `devenv update` to refresh the pins.

If you also use [`direnv`](https://direnv.net/docs/installation.html), run `direnv allow` once and the environment loads automatically whenever you enter the directory.

To build the installable package run `devenv build outputs.secret-santa`, and to
build the container image run `devenv build outputs.container` - or `container-load`
to build it and load it straight into Docker. Both come from the same
`derivation.nix` and the same pinned nixpkgs as the dev shell.

## Usage

### Running Directly

Run the Secret Santa tool from the command line, specifying participants and optional server settings.

```bash
secretsanta [options] santas...
```

From a `devenv` shell you can also use the `santa` helper, or `python -m secretsanta`.

#### Required Argument

- `santas` - Names of people participating in the Secret Santa event.

#### Optional Arguments

- `--print_host` - Hostname for generated links. Default: `localhost`.
- `--port` - Port for the web server. Default: `80`.
- `--tls-cert` - Path to a TLS certificate for HTTPS.
- `--tls-key` - Path to a TLS key. If cert and key are not both given, a throwaway
  self-signed certificate is generated at startup and browsers will warn.
- `--state-dir` - Directory holding **one state file per seed**, named
  `round-<seed>.json`, with that round's assignment and wishlists. Without it nothing
  is persisted and a restart invalidates every link. **These files contain every
  participant's secret - treat the directory as a credential store.**
- `--new-round` - Discard an existing state file and draw again, deleting all
  wishes. Note it only invalidates the distributed links if the seed also changes
  (see below).
- `--seed` - Fixes the entire round. The same seed and the same participants
  reproduce the same assignment **and the same links**, in whatever order the names
  are given. Defaults to 128 fresh random bits, so links are unpredictable unless
  you pin the seed yourself.

  **The seed is a master secret.** Anyone who learns it can derive every
  participant's link, and a link is a write capability - it permanently locks that
  person's wishlist and reveals their santee's wishes. Guard the seed as closely as
  the links. It is printed to stdout on startup, so it lands in your terminal
  scrollback and in `docker logs`.

  A seed cannot restore the *wishes* people added - only `--state-dir` does that.

#### Example

To assign Secret Santa participants and run the server on `localhost`, port `5000`:

```bash
secretsanta --print_host "localhost" --port 5000 Alice Bob Charlie
```

This will generate and print unique links for each participant, displaying their Secret Santa assignment when visited.

### Using the `run.sh` Script

The `run.sh` script simplifies deployment by building the container image with Nix,
loading it into Docker and running it. This script is designed for secure HTTPS
deployments with TLS.

There is no Dockerfile. The image is defined in `container.nix` via
`dockerTools.buildLayeredImage`, so it contains only the runtime closure of the
package - no Nix daemon, no build dependencies - and nothing is fetched or compiled
inside a container. That is **257 MB** against the **1.56 GB** the previous
`FROM nixos/nix` Dockerfile produced, and it reuses the one nixpkgs pin from
`devenv.lock`.

`run.sh` builds it with `devenv build outputs.container` rather than
`nix-build container.nix`, because devenv keeps its nixpkgs in the devenv profile -
a GC root. A bare `builtins.fetchTarball` result is not rooted, so on a machine
under disk pressure (Nix's `min-free` auto-GC) it can be collected mid-build. If you
do not have devenv, `nix-build container.nix && docker load -i result` works too.

#### Usage

Ensure you have a TLS certificate and key, then run the script as follows:

```bash
./run.sh [participants...]
```

#### Environment Variables

The script uses the following environment variables, with default values if not specified:

- `TLS_CERT` - Path to the TLS certificate file. Default: `./cert.pem`.
- `TLS_KEY` - Path to the TLS key file. Default: `./key.pem`.
- `PORT` - The port the web server will use. Default: `42418`.
- `STATE_DIR` - Host directory holding the per-seed state files. Default: `./state`, created if missing.

The script will check that `TLS_CERT` and `TLS_KEY` exist. If not, it will exit with an error.

`STATE_DIR` is mounted as a *directory* rather than mounting the state file itself:
the file is replaced atomically via `os.replace()`, and renaming over a bind-mounted
file fails with `EBUSY`.

The container runs as the invoking user (`--user "$(id -u):$(id -g)"`), so
state files end up owned by you and mode `0600` - readable and removable without
`sudo`. Nothing in the container needs root; the port is unprivileged.

If an earlier version left you with a root-owned `state/`, take it back once with:

```bash
sudo chown -R "$(id -u):$(id -g)" state/
```

`run.sh` checks the directory is writable before starting and prints that command if
it is not.

#### Example

To run the tool with three participants (`Alice`, `Bob`, and `Charlie`), using `cert.pem` and `key.pem` in the current directory, run:

```bash
./run.sh Alice Bob Charlie
```

This command builds the image with Nix, loads it into Docker and starts a
containerized web server listening on the specified port (`42418` by default). Each
participant receives a unique link to their assignment page on the secure HTTPS
server.

The image includes BusyBox, so `docker exec <container> sh` works when you need to
look inside a running container.

### Output

The tool prints a list of links, one for each participant, displaying their Secret Santa assignment:

```
Alice: https://localhost:42418/<unique_secret>
Bob: https://localhost:42418/<unique_secret>
Charlie: https://localhost:42418/<unique_secret>
```

The links are printed in a shuffled order so the output itself does not reveal who
gives to whom. Each participant can view only their own assignment using their
unique link.

## Wishlists

Each participant's page has a box for adding wishes. Their Secret Santa - and nobody
else - sees that list on their own page.

- **Add as many as you like, whenever you like.** There are no slots and no deadline;
  type a wish, press the button, it appears. A santa watching the page sees new
  wishes arrive without reloading.
- **A wish can be taken back for 3 hours, then it is permanent.** Each of your own
  wishes shows how long it stays removable, counting down; once the window closes the
  remove control goes and the wish stays on the list for good. Your santa may already
  have read it, which is the whole reason the window is short rather than open-ended.
- Wishes are capped at 100 characters each (a single-line field, not a paragraph),
  and there is a generous per-person limit as an abuse backstop. Neither is announced
  on the page: over-long input is rejected rather than silently truncated, and the
  limit only shows up if somebody actually reaches it.

The window is judged by the **server** clock and re-checked when the request arrives,
so a phone with a wrong clock cannot talk the app into deleting a fixed wish. The
countdown is only a hint; it is sent as remaining seconds rather than a deadline, so
clock skew cannot corrupt it.

Wishes restored from a state file written by an older version carry no timestamp.
Those are treated as permanent rather than freshly added - a migration must never
hand somebody the ability to delete a wish they previously could not.

To remove a wish after its window has closed, stop the server, edit it out of the
state file by hand, and restart. There is deliberately no HTTP route for it: the
secret in the URL is the only credential, so anyone who could delete an old wish is
exactly the person who could have added it.

### Restart behaviour

State is kept **per seed**: `--state-dir` holds one `round-<seed>.json` per round,
and the seed decides which one a run uses.

- **With `--seed`** - the run resumes exactly that round. The stored assignment,
  secrets and wishes are reused, so every link already handed out keeps working. The
  name list may be given in a different order.
- **Without `--seed`** - the seed is random, so it names a file that does not exist
  yet and the run **always starts a fresh round**. It never adopts an earlier one.
- Rounds therefore coexist. Delete `round-<seed>.json` to discard one.

Adding or removing a participant from a stored round makes the tool refuse to start,
rather than silently invalidating every distributed link; use `--new-round` if that
is really what you want.

Without a state directory, passing the same `--seed` still reproduces the same links
and assignment, so the round survives a restart - but every wish added is lost,
because nothing was written down. Use `--state-dir` for a real exchange.

## API

The HTTP API is documented and browsable:

- `/docs` - Swagger UI
- `/redoc` - ReDoc
- `/openapi.json` - the OpenAPI schema

Swagger UI is loaded from a CDN, so no static assets ship with this project.

Every API call is keyed by the participant's secret as the first path segment -
that secret is the only credential, equivalent to a bearer token. A request with an
unknown or malformed secret returns `404` and changes nothing. The participant pages
themselves are deliberately excluded from the schema.

## Link previews

Shared links unfurl into a card in chat apps. The card is **deliberately blank of
content**: a generic title, a generic line of German, and a snowy background drawn
at `/{secret}/card.png`. It never names the owner, the recipient or any wish.

That is not shyness. A participant link is a capability URL, so pasting one into a
group chat unfurls it for everybody in the room and hands it to the provider's
crawler. A card that said "Alice, du bist Secret Santa von Bob" would spoil the
surprise for the whole group - which is the same reason the page `<title>` is
generic too.

Worth knowing before you distribute links: **a preview is generated by the chat
provider fetching the link**, so the secret reaches their infrastructure whether or
not you want a card. That is inherent to pasting a capability URL into a chat, not
something these tags introduce. Send links one-to-one.

## Running on the public internet

This started life as a tool for a LAN evening. If you expose it publicly, be aware:

- **Use a real certificate.** The generated self-signed fallback trains participants
  to click through browser warnings.
- **Behind a reverse proxy**, pass uvicorn's `--proxy-headers` /
  `--forwarded-allow-ips`, or logs will show the proxy's address.
- **Secret links appear in logs.** Access logs, `docker logs` and the state file are
  all credential stores; protect them accordingly. So is the **seed**, which is
  printed on startup and derives every link.
- **There is no rate limiting.** Secrets carry ~89 bits of entropy so guessing is
  impractical, but a leaked link grants full access to that participant's page.

## License

This project is open-source and available under the MIT License.
