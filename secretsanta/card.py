"""The image a chat app shows when someone shares their link.

Deliberately says **nothing**. No name, no assignment, no wishes -- just a
Christmas backdrop. A participant link is a capability URL, and pasting one
into a group chat hands the preview to everyone in that chat as well as to the
provider's crawler. A card that named the recipient would spoil the surprise
for the whole room, which is the same reason the page ``<title>`` is generic.

Drawn here rather than vendored, so there is still no binary asset in the
repository and nothing is fetched at runtime. PNG is written by hand on top of
``zlib``: scrapers are unreliable with SVG, and a raster encoder is about forty
lines when the picture is this simple.

Rendered lazily and cached, like the audio -- a 1200x630 image costs real time
to build and most runs never serve one.
"""

import struct
import zlib

WIDTH = 1200
#: 1.91:1, the aspect ratio Open Graph consumers crop to.
HEIGHT = 630

_TOP = (7, 25, 42)  # #07192a, the page's night sky
_BOTTOM = (16, 46, 66)
_GARLAND = ((210, 57, 43), (237, 192, 101), (46, 125, 50))
_GARLAND_H = 16
_SNOW = (247, 243, 232)


def _snowflakes() -> list[tuple[int, int, int]]:
    """Scattered dots as (x, y, radius).

    A fixed sequence, not ``random``: the card is byte-identical on every
    render, so caches and conditional requests behave, and two servers of the
    same version serve the same bytes.
    """
    flakes: list[tuple[int, int, int]] = []
    seed = 0x5EED
    for _ in range(190):
        # A plain LCG. Deterministic across platforms and Python versions,
        # which `random` does not promise and `hash` certainly does not.
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        x = seed % WIDTH
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        y = _GARLAND_H + seed % (HEIGHT - _GARLAND_H)
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        flakes.append((x, y, 1 + seed % 3))
    return flakes


def _rows() -> list[bytearray]:
    """One RGB scanline per row: a vertical gradient, a garland, then snow."""
    rows = []
    for y in range(HEIGHT):
        if y < _GARLAND_H:
            row = bytearray()
            for x in range(WIDTH):
                row += bytes(_GARLAND[(x // 40) % len(_GARLAND)])
        else:
            # Constant per row, so build one pixel and repeat it rather than
            # interpolating 1200 times.
            t = y / (HEIGHT - 1)
            pixel = bytes(round(_TOP[i] + (_BOTTOM[i] - _TOP[i]) * t) for i in range(3))
            row = bytearray(pixel * WIDTH)
        rows.append(row)

    for cx, cy, radius in _snowflakes():
        for dy in range(-radius, radius + 1):
            y = cy + dy
            if not (_GARLAND_H <= y < HEIGHT):
                continue
            span = radius - abs(dy)
            for dx in range(-span, span + 1):
                x = cx + dx
                if 0 <= x < WIDTH:
                    rows[y][x * 3 : x * 3 + 3] = bytes(_SNOW)
    return rows


def _chunk(tag: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + tag
        + payload
        + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    )


def _render_png() -> bytes:
    # Filter type 0 (None) in front of every scanline. The picture is flat
    # colour and long runs, so deflate handles it without help from a smarter
    # filter, and this keeps the encoder honest and short.
    raw = b"".join(b"\x00" + bytes(row) for row in _rows())
    ihdr = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def __getattr__(name: str) -> bytes:
    """Render on first access, then cache into the module globals.

    Same trick as ``music``: importing the app must not pay for an image that
    most runs never serve. The second access is a plain module-dict hit.
    """
    if name == "PNG_BYTES":
        value = _render_png()
        globals()["PNG_BYTES"] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_png() -> bytes:
    """Explicit accessor, for callers that would rather not rely on the hook."""
    return PNG_BYTES  # type: ignore[name-defined]  # noqa: F821
