"""Christmas background music, synthesised rather than shipped.

No audio file is vendored and nothing is fetched from a CDN: the melody is
"Jingle Bells" (James Lord Pierpont, 1857 -- long in the public domain), played
on a synthesised music box and rendered to a WAV at import time.

The timbre is additive: each note is a stack of partials, every one with its own
exponential decay, which is what a struck metal bar actually does and what makes
this read as a music box rather than a beep. A detuned pair per partial gives a
slow chorus, a plucked bass outlines the harmony, and a short feedback delay puts
it in a room instead of a vacuum. 22.05 kHz 16-bit, because 8-bit at 8 kHz
sounded like a 1980s greetings card.

Served from a route rather than inlined, so the page stays a few kilobytes and
the audio is only fetched if it is actually played.
"""

import array
import io
import math
import wave

SAMPLE_RATE = 22050
BEAT_SECONDS = 0.34

#: (ratio, amplitude, decay). Slightly inharmonic upper partials and a fast
#: decay on the high ones: bright on the attack, mellow once it rings.
_PARTIALS: tuple[tuple[float, float, float], ...] = (
    (1.00, 1.00, 1.6),
    (2.00, 0.42, 2.6),
    (3.01, 0.20, 4.0),
    (4.02, 0.11, 5.6),
    (5.98, 0.055, 7.5),
    (8.04, 0.025, 9.5),
)

#: Detune in cents for the doubled voice, for a slow chorus shimmer.
_DETUNE_CENTS = 7.0

_NOTES = {
    "C3": 130.81,
    "D3": 146.83,
    "E3": 164.81,
    "F3": 174.61,
    "G3": 196.00,
    "A3": 220.00,
    "B3": 246.94,
    "C4": 261.63,
    "D4": 293.66,
    "E4": 329.63,
    "F4": 349.23,
    "G4": 392.00,
    "A4": 440.00,
    "B4": 493.88,
    "C5": 523.25,
    "D5": 587.33,
    "E5": 659.26,
    "F5": 698.46,
    "G5": 783.99,
}

#: Melody: the verse ("Dashing through the snow") then the chorus, as
#: (note or None for a rest, beats).
_MELODY: tuple[tuple[str | None, float], ...] = (
    # Dashing through the snow, in a one-horse open sleigh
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
    # O'er the fields we go, laughing all the way
    ("F4", 1),
    ("F4", 1),
    ("F4", 1.5),
    ("F4", 0.5),
    ("F4", 1),
    ("E4", 1),
    ("E4", 1),
    ("E4", 0.5),
    ("E4", 0.5),
    ("E4", 1),
    ("D4", 1),
    ("D4", 1),
    ("E4", 1),
    ("D4", 2),
    ("G4", 2),
    # Jingle bells, jingle bells, jingle all the way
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
    # Oh what fun it is to ride in a one-horse open sleigh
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
    (None, 2),
)

#: Bass: root notes under the melody, one per bar, same length in beats.
_BASS: tuple[tuple[str | None, float], ...] = (
    ("C3", 4),
    ("C3", 4),
    ("C3", 4),
    ("G3", 4),
    ("F3", 4),
    ("C3", 4),
    ("G3", 4),
    ("G3", 4),
    ("C3", 4),
    ("C3", 4),
    ("C3", 4),
    ("G3", 4),
    ("F3", 4),
    ("C3", 4),
    ("G3", 4),
    ("C3", 4),
    (None, 2),
)


def _voice(
    frequency: float,
    seconds: float,
    partials: tuple[tuple[float, float, float], ...],
    amplitude: float,
) -> list[float]:
    """One struck note: detuned pairs of exponentially decaying partials."""
    total = int(SAMPLE_RATE * seconds)
    out = [0.0] * total
    if frequency <= 0.0:
        return out

    # A couple of milliseconds of attack. Without it the waveform starts
    # mid-cycle and every note begins with an audible click.
    attack = max(1, int(0.004 * SAMPLE_RATE))
    detune = 2.0 ** (_DETUNE_CENTS / 1200.0)

    for ratio, partial_amp, decay in partials:
        for freq in (frequency * ratio, frequency * ratio * detune):
            omega = 2.0 * math.pi * freq / SAMPLE_RATE
            if freq > SAMPLE_RATE * 0.45:
                continue  # above Nyquist-ish: would alias into mush
            gain = partial_amp * amplitude * 0.5
            for i in range(total):
                envelope = math.exp(-decay * i / SAMPLE_RATE)
                if i < attack:
                    envelope *= i / attack
                out[i] += gain * envelope * math.sin(omega * i)
    return out


def _render_line(
    notes: tuple[tuple[str | None, float], ...],
    partials: tuple[tuple[float, float, float], ...],
    amplitude: float,
    total_samples: int,
) -> list[float]:
    """Lay one monophonic line out on a buffer, letting notes ring past their
    nominal length -- a music box does not stop when the next note starts."""
    buffer = [0.0] * total_samples
    cursor = 0
    for name, beats in notes:
        step = int(SAMPLE_RATE * beats * BEAT_SECONDS)
        if name is not None:
            # Ring for up to a second beyond the note, so the decay tail
            # overlaps the next note instead of being cut off.
            ring = beats * BEAT_SECONDS + 1.0
            voice = _voice(_NOTES[name], ring, partials, amplitude)
            for i, sample in enumerate(voice):
                index = cursor + i
                if index >= total_samples:
                    break
                buffer[index] += sample
        cursor += step
    return buffer


def _reverb(signal: list[float]) -> list[float]:
    """A few feedback delay taps. Not a real reverb, but it stops the music box
    sounding like it is in an anechoic chamber."""
    out = list(signal)
    for delay_ms, gain in ((67.0, 0.26), (113.0, 0.18), (173.0, 0.11)):
        delay = int(SAMPLE_RATE * delay_ms / 1000.0)
        for i in range(delay, len(out)):
            out[i] += gain * out[i - delay]
    return out


def _render_wav() -> bytes:
    beats = sum(b for _, b in _MELODY)
    total = int(SAMPLE_RATE * (beats * BEAT_SECONDS + 1.5))

    melody = _render_line(_MELODY, _PARTIALS, 0.80, total)
    # Bass: fewer, softer partials and a slower decay, so it supports rather
    # than competes with the melody.
    bass = _render_line(
        _BASS, ((1.0, 1.0, 1.1), (2.0, 0.28, 2.0), (3.0, 0.08, 3.2)), 0.42, total
    )

    mixed = _reverb([melody[i] + bass[i] for i in range(total)])

    peak = max((abs(x) for x in mixed), default=1.0) or 1.0
    # Normalise to -1.5 dBFS, then a soft knee on the peaks so the loudest
    # chord does not clip into a buzz.
    scale = 0.84 / peak
    frames = array.array("h")
    for sample in mixed:
        value = sample * scale
        value = math.tanh(value * 1.2) / math.tanh(1.2)
        frames.append(int(max(-32768, min(32767, value * 32767))))

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(frames.tobytes())
    return buffer.getvalue()


#: Rendered once at import, so the route is a byte copy rather than per-request
#: synthesis. Costs a second or so of startup and a couple of MB resident.
WAV_BYTES: bytes = _render_wav()
