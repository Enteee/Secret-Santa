#!/usr/bin/env python
"""Regenerate the README screenshots.

    devenv shell -- python docs/make_screenshots.py

**Use the placeholder roster below and nothing else.** These images are
committed and pushed, so a screenshot taken against a real round publishes the
participants' names -- and, worse, tells anyone reading the repository who is
buying for whom. That has happened once already. The names here are the
textbook placeholders precisely so nobody mistakes them for real people.

Playwright is a dev-only dependency (devenv.nix, deliberately not in
derivation.nix), so this script is not part of the package or the container.
"""

import json
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

#: Obvious placeholders. Do not replace with real participants -- see above.
ROSTER = ("Alice", "Bob", "Carol")
SEED = 1234
PORT = 8531

#: What the sample wishlists say. Deliberately mundane and non-identifying.
RECIPIENT_WISHES = ("Wollsocken, Größe 43", "Ein Buch über Pilze", "Kaffeebohnen")
OWN_WISHES = ("Eine gute Flasche Wein",)

HERE = Path(__file__).resolve().parent
SHOTS = HERE / "screenshots"
ROOT = HERE.parent

# Running this as `python docs/make_screenshots.py` puts docs/ on sys.path, not
# the repository root, so the package would not import.
sys.path.insert(0, str(ROOT))


from secretsanta import decor  # noqa: E402  (needs ROOT on sys.path)


def post(base: str, secret: str, wish: str) -> None:
    body = urllib.parse.urlencode({"wish": wish}).encode()
    request = urllib.request.Request(
        f"{base}/{secret}/wishes",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    ctx = ssl._create_unverified_context()
    try:
        urllib.request.urlopen(request, context=ctx).read()
    except urllib.error.HTTPError as exc:  # 303 is success for this form
        if exc.code not in (200, 303):
            raise


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    state = HERE / ".shot-state"
    subprocess.run(["rm", "-rf", str(state)], check=False)
    state.mkdir()

    log = (HERE / ".shot.log").open("w")
    server = subprocess.Popen(
        [sys.executable, "-m", "secretsanta", "--port", str(PORT),
         "--print_host", "party.example.org", "--state-dir", str(state),
         "--seed", str(SEED), *ROSTER],
        stdout=log, stderr=subprocess.STDOUT, cwd=ROOT,
    )  # fmt: skip
    try:
        for _ in range(240):
            time.sleep(0.5)
            if "Uvicorn running" in (HERE / ".shot.log").read_text():
                break
        else:
            raise SystemExit("server did not start; see docs/.shot.log")

        round_file = state / f"round-{SEED}.json"
        data = json.loads(round_file.read_text())
        by_key = {p["key"]: p for p in data["participants"]}
        me = data["participants"][0]
        santee = by_key[me["recipient"]]
        base = f"https://localhost:{PORT}"

        for wish in RECIPIENT_WISHES:
            post(base, santee["secret"], wish)
        for wish in OWN_WISHES:
            post(base, me["secret"], wish)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--ignore-certificate-errors"])

            # --- the participant page, on a phone --------------------------
            page = browser.new_context(
                viewport={"width": 390, "height": 844},
                device_scale_factor=2,
                ignore_https_errors=True,
            ).new_page()
            page.goto(f"{base}/{me['secret']}")
            page.wait_for_timeout(1500)
            # Freeze the sleigh somewhere it is visibly *behind* the card:
            # down the left margin, which is the whole point of z-index 0.
            page.add_style_tag(
                content=(
                    ".sleigh{animation:none!important;"
                    "transform:translate(-4vw,62vh)!important;width:190px!important}"
                    ".parcel,.leg,.santa,.rig{animation:none!important}"
                )
            )
            page.wait_for_timeout(300)
            page.screenshot(path=str(SHOTS / "participant.png"), full_page=True)

            # --- the sleigh on its own -------------------------------------
            art = browser.new_context(
                viewport={"width": 1240, "height": 560}, device_scale_factor=2
            ).new_page()
            art.set_content(
                f"<body style='margin:0;background:#0b1f33;display:grid;"
                f"place-items:center;height:560px'>"
                f"<style>{decor.CSS}"
                f".sleigh{{position:static!important;animation:none!important;"
                f"width:1040px!important}}"
                f".parcel{{animation:none!important;opacity:1!important}}</style>"
                f"<div>{decor._SVG.format(style='')}</div></body>"
            )
            art.wait_for_timeout(400)
            art.screenshot(path=str(SHOTS / "sleigh.png"))

            # --- the API docs ----------------------------------------------
            docs = browser.new_context(
                viewport={"width": 1240, "height": 900}, ignore_https_errors=True
            ).new_page()
            docs.goto(f"{base}/docs", wait_until="networkidle")
            docs.wait_for_timeout(1200)
            docs.screenshot(path=str(SHOTS / "api.png"))

            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
        subprocess.run(["rm", "-rf", str(state), str(HERE / ".shot.log")], check=False)

    for shot in sorted(SHOTS.glob("*.png")):
        print(f"{shot.relative_to(ROOT)}  {shot.stat().st_size // 1024} KiB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
