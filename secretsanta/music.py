"""Christmas background music, synthesised rather than shipped.

No audio file is vendored and nothing is fetched from a CDN: the melody is
"Jingle Bells" (James Lord Pierpont, 1857 -- long in the public domain), turned
into a small mono WAV at import time. It is served from a route rather than
inlined as a data: URI, so the page stays a few kilobytes and the audio is only
fetched if someone actually presses play.

Browsers will not autoplay audio without a prior user gesture, and the
participant pages carry no JavaScript to arrange one, so this is a player the
visitor starts -- not sound that ambushes them. That is also the better
behaviour for a link someone opens on a phone in company.
"""

import io
import math
import wave

#: 8 kHz mono is lo-fi, which suits a bell-ish square-ish melody, and keeps the
#: response around 80 kB instead of half a megabyte.
SAMPLE_RATE = 8000
BEAT_SECONDS = 0.32
AMPLITUDE = 0.34

_NOTES = {
    "C4": 261.63,
    "D4": 293.66,
    "E4": 329.63,
    "F4": 349.23,
    "G4": 392.00,
    "A4": 440.00,
    "B4": 493.88,
    "C5": 523.25,
    "D5": 587.33,
    "G3": 196.00,
    "-": 0.0,  # rest
}

#: The chorus, twice through with a rest between, so `loop` on the audio
#: element rejoins it sensibly: "Jingle bells, jingle all the way..."
_MELODY: list[tuple[str, float]] = [
    # Jingle bells, jingle bells,
    ("E4", 1),
    ("E4", 1),
    ("E4", 2),
    ("E4", 1),
    ("E4", 1),
    ("E4", 2),
    # jingle all the way.
    ("E4", 1),
    ("G4", 1),
    ("C4", 1.5),
    ("D4", 0.5),
    ("E4", 4),
    # Oh what fun it is to ride
    ("F4", 1),
    ("F4", 1),
    ("F4", 1.5),
    ("F4", 0.5),
    ("F4", 1),
    ("E4", 1),
    ("E4", 1),
    ("E4", 0.5),
    ("E4", 0.5),
    # in a one-horse open sleigh.
    ("E4", 1),
    ("D4", 1),
    ("D4", 1),
    ("E4", 1),
    ("D4", 2),
    ("G4", 2),
    ("-", 2),
    # Dashing through the snow
    ("E4", 1),
    ("E4", 1),
    ("E4", 2),
    ("E4", 1),
    ("E4", 1),
    ("E4", 2),
    ("E4", 1),
    ("G4", 1),
    ("C4", 1.5),
    ("D4", 0.5),
    ("E4", 4),
    ("F4", 1),
    ("F4", 1),
    ("F4", 1.5),
    ("F4", 0.5),
    ("F4", 1),
    ("E4", 1),
    ("E4", 1),
    ("E4", 0.5),
    ("E4", 0.5),
    ("G4", 1),
    ("G4", 1),
    ("F4", 1),
    ("D4", 1),
    ("C4", 4),
    ("-", 2),
]


def _render_note(frequency: float, seconds: float) -> bytearray:
    """One note as unsigned 8-bit samples.

    Sine plus a quiet third harmonic for a little bite, under an attack/decay
    envelope. The envelope is the point: stepping straight from silence to a
    waveform mid-cycle clicks audibly, and a loop of clicks is unpleasant.
    """
    total = int(SAMPLE_RATE * seconds)
    out = bytearray(total)
    if frequency <= 0.0:
        # A rest still has to be silence at the 8-bit midpoint, not zero, or it
        # reads as a DC jump and clicks just like a bad envelope would.
        return bytearray(b"\x80" * total)

    attack = max(1, int(0.012 * SAMPLE_RATE))
    release = max(1, int(0.09 * SAMPLE_RATE))
    omega = 2.0 * math.pi * frequency / SAMPLE_RATE

    for i in range(total):
        if i < attack:
            envelope = i / attack
        elif i > total - release:
            envelope = max(0.0, (total - i) / release)
        else:
            envelope = 1.0
        # Slight decay across the note so repeated quarters do not sound flat.
        envelope *= 1.0 - 0.35 * (i / total)

        value = math.sin(omega * i) + 0.22 * math.sin(3.0 * omega * i)
        sample = 128 + int(127 * AMPLITUDE * envelope * value)
        out[i] = min(255, max(0, sample))
    return out


def _render_wav() -> bytes:
    frames = bytearray()
    for name, beats in _MELODY:
        frames += _render_note(_NOTES[name], beats * BEAT_SECONDS)

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(1)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(bytes(frames))
    return buffer.getvalue()


#: Rendered once at import. Roughly 80 kB, so it is cheap to hold and the route
#: is a plain byte copy rather than per-request synthesis.
WAV_BYTES: bytes = _render_wav()
