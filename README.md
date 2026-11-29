<div align="center">

# 🎄 Secret Santa

**Draw names, hand everyone a private link, let them build a wishlist.**

No accounts, no database, no app to install — one Python process and a link per person.

<img src="docs/screenshots/sleigh.png" alt="Santa on a sledge pulled by a reindeer" width="620">

</div>

---

Everyone gets a URL that only they have. Opening it tells them who they are buying
for, shows that person's wishlist, and lets them add wishes of their own. The secret
in the URL *is* the login — there is nothing else to remember.

<table>
<tr>
<td width="46%" valign="top">

<img src="docs/screenshots/participant.png" alt="A participant's page on a phone">

</td>
<td valign="top">

### What a participant sees

- **Who they're buying for**, and nothing about anyone else's draw.
- **Their recipient's wishlist**, updating live — new wishes appear without a reload.
- **Their own wishes**, added one at a time, whenever they like.
- A **countdown** on each wish: three hours to take it back, then it is permanent.
- Christmas music that starts quietly, a mute button, and a sleigh drifting past
  behind the card.

Mobile first, because that is where a link in a chat gets opened.

</td>
</tr>
</table>

## Quick start

```bash
secretsanta --print_host party.example.org --port 443 --state-dir ./state Alice Bob Carol
```

It prints one link per person, in shuffled order so the output itself gives nothing
away:

```
Seed (MASTER SECRET -- derives every link below): 170504544068841007599446263620804412501
State file: state/round-170504544068841007599446263620804412501.json
Carol: https://party.example.org:443/x6LzxOXdueBFxMu
Alice: https://party.example.org:443/SbBUqmLKSZbdBOi
Bob: https://party.example.org:443/g7ZM8Rjzl8Cxer6
```

Send each person their own line. That is the whole setup.

> [!WARNING]
> The seed derives **every** link. Treat that first line as sensitive as the links
> themselves — anyone who has it can open everybody's page.

### With Docker

```bash
TLS_CERT=./cert.pem TLS_KEY=./key.pem ./run.sh Alice Bob Carol
```

Builds the image with Nix, loads it into Docker and runs it. See
[Deployment](#deployment).

### With devenv

```bash
devenv shell       # python, fastapi, pytest, black, playwright
santa Alice Bob Carol    # run from the working tree
test                     # pytest
fmt                      # black
```

## Options

| Flag | What it does |
|---|---|
| `santas` | The participants. At least two — one person would draw themselves. |
| `--print_host` | Hostname used in the printed links. Default `localhost`. |
| `--port` | Port to serve on. Default `80`. |
| `--tls-cert`, `--tls-key` | TLS pair. Without both, a throwaway self-signed certificate is generated at startup. |
| `--state-dir` | Directory holding one `round-<seed>.json` per round. Without it, nothing is persisted. |
| `--seed` | Fixes the whole round. **Master secret** — see below. |
| `--new-round` | Redraw this seed's round, discarding its wishes. |

## How it works

### Wishlists

Add as many wishes as you like, whenever you like — there are no slots and no
deadline. A wish can be taken back for **three hours**, counting down on the button;
after that it stays, because your santa may already have read it.

The santa sees the same countdown as *"noch 2 Std. 59 Min. änderbar"*, so they know
not to buy anything yet.

Nothing can remove a wish after its window closes — not even the owner. To delete one
anyway, stop the server, edit it out of the state file and restart. There is
deliberately no route for it: the secret in the URL is the only credential, so anyone
who could delete an old wish is exactly the person who added it.

### Rounds, seeds and restarts

A round is a pure function of the seed and the *set* of participants. The same seed
and the same names reproduce the same assignment **and the same links**, whatever
order you type the names in.

State is kept per seed, one file each:

- **With `--seed`** — resumes exactly that round. Every link already handed out keeps
  working.
- **Without `--seed`** — a fresh random seed, so a new round every time. It never
  adopts an earlier one.
- Adding or removing a participant refuses to start rather than silently invalidating
  every distributed link. Use `--new-round` if that is really what you want.

Secrets are derived with a keyed hash rather than drawn from one PRNG stream, so a
leaked link tells you nothing about anybody else's.

### The API

Self-documenting at **`/docs`** (Swagger UI), `/redoc` and `/openapi.json`.

<img src="docs/screenshots/api.png" alt="Swagger UI showing the wishes endpoints" width="100%">

Every call is keyed by the participant's secret as the first path segment — that
secret is the only credential, equivalent to a bearer token. A request with an
unknown or malformed secret gets `404` and changes nothing. The participant pages
themselves are deliberately excluded from the schema.

## Deployment

```bash
TLS_CERT=./cert.pem TLS_KEY=./key.pem STATE_DIR=./state ./run.sh Alice Bob Carol
```

The image is defined in `container.nix` via `dockerTools.buildLayeredImage` — there is
no Dockerfile. It contains only the runtime closure, which is **257 MB** against the
1.56 GB a `FROM nixos/nix` build produced, and nothing is fetched or compiled inside a
container.

The container runs as the invoking user, so `state/` stays readable and deletable
without `sudo`. `STATE_DIR` is mounted as a *directory*, not a file: the state file is
replaced atomically via `os.replace()`, and renaming over a bind-mounted file fails
with `EBUSY`.

### Running on the public internet

- **Use a real certificate.** The self-signed fallback trains people to click through
  browser warnings.
- **Serve on 443.** Most chat apps refuse to generate link previews for non-standard
  ports.
- **Behind a reverse proxy**, pass uvicorn's `--proxy-headers` / `--forwarded-allow-ips`.
- **Links appear in logs.** Access logs, `docker logs`, the state file and the printed
  seed are all credential stores.

### Link previews

Shared links unfurl into a card that is **deliberately blank of content** — a generic
title, one line of German, and a snowy background. It never names the owner, the
recipient or any wish.

That is not shyness. A participant link is a capability URL, so pasting one into a
group chat unfurls it for everybody in the room. A card reading *"Alice, du bist
Secret Santa von Bob"* would spoil the surprise for the whole group.

> [!NOTE]
> A preview exists **because the chat provider fetches the link**, so the secret
> reaches their infrastructure either way. That is inherent to pasting a capability
> URL into a chat. Send links one-to-one.

## Development

```bash
devenv shell
test                 # 373 tests
fmt                  # black
devenv build outputs.secret-santa    # the package
devenv build outputs.container       # the OCI image
container-load                       # build it and load into Docker
```

`devenv.lock` is the only nixpkgs pin in the repository — `nixpkgs.nix` resolves it, so
the dev shell, `nix-build` and the container image all agree by construction.

Playwright is a dev dependency for driving the real page in a browser. Inspecting
rendered HTML as a string cannot catch *"the santa flies backwards"*; that one took a
screenshot to spot.

## Requirements

- **Python 3.11+** with FastAPI, Pydantic, uvicorn, Jinja2, python-multipart, cryptography
- **Docker** and **[devenv](https://devenv.sh)** if using `run.sh`

The `devenv` shell provides all of it. Otherwise:

```bash
pip install fastapi uvicorn pydantic jinja2 python-multipart cryptography
```

## License

MIT.
