"""Christmas background music, synthesised rather than shipped.

No audio file is vendored and nothing is fetched from a CDN or the network: the
tune is "Jingle Bells" (James Lord Pierpont, published in the United States in
1857 as "One Horse Open Sleigh"), which is public domain -- a US publication
from 1857 is long past any copyright term, in the words and the music alike.
This module synthesises its own performance of it from scratch, so there is no
recording involved either and nothing at all to license.

What it plays
-------------
The sixteen-bar chorus, once, as a seamless loop: a music-box lead over a
quarter-note arpeggio of the actual chords (C, F, D7, G7), a plucked bass on the
strong beats, and a sleigh-bell shake. The last bar is a held C major whose ring
is wrapped back onto the opening, so the `loop` attribute on the <audio> element
rejoins the top of the tune without a click and without a gap.

How it is synthesised
---------------------
Every pitched voice is a *wavetable* struck note. For a given pitch we build one
short chunk holding exactly ``_TABLE_CYCLES`` cycles of a partial stack, tile it
with ``list.__mul__``, and multiply by a precomputed envelope -- so a note costs
one list comprehension instead of a per-sample oscillator loop. Two layers per
note (a slow "warm" stack plus a fast-decaying "bright" stack with a couple of
inharmonic partials) give the struck-metal spectrum that reads as a music box:
bright on the attack, a clean hum once it rings.

Notes are memoised per (voice, pitch, tuning, ring length), which is what makes
this affordable: the chorus has fifty melody notes but only five melody pitches.
Velocity, timing jitter and panning are applied when a cached note is mixed, and
each pitch comes in two tunings a few cents apart, alternated, so a run of the
same note is never the same buffer twice. Sleigh bells are noise bursts through
a bank of two-pole resonators, in four variants, panned decorrelated. The room is
three parallel feedback combs run at a quarter of the sample rate -- all the
bandwidth a dark reverb tail needs, and a quarter of the work.

Nothing but the standard library: no numpy, no audio files, and the hot loops are
arranged so CPython does the arithmetic in C (``map(operator.add, ...)``, slice
assignment, ``list.__mul__``, ``math.sumprod``) wherever it can. Buffers are
Python lists while they are being mixed (faster element access) and compact
``array('d')`` afterwards (a twentieth of the memory).

Rendering is *lazy*: ``WAV_BYTES`` is produced on first access through a module
``__getattr__`` and then cached in the module globals, so importing this module
-- and therefore ``secretsanta.api`` -- costs nothing. The audio is served from a
route rather than inlined, so the page stays a few kilobytes and the loop is only
rendered if somebody actually plays it.
"""

import array
import io
import math
import random
import sys
import wave
from operator import add
from typing import NamedTuple

SAMPLE_RATE = 22050
CHANNELS = 2
SAMPLE_WIDTH = 2

#: 0.42 s per beat is ~143 bpm and an exact 9261 samples, so the loop is a whole
#: number of beats *and* a multiple of four (the reverb decimates by four).
BEAT_SECONDS = 0.42
_BEAT_SAMPLES = round(BEAT_SECONDS * SAMPLE_RATE)
_BEATS_PER_BAR = 4
_BARS = 16
_LOOP_SAMPLES = _BEAT_SAMPLES * _BEATS_PER_BAR * _BARS

#: Longest ring of any note: how far past the loop point we render before
#: wrapping the overhang back onto the start.
_TAIL_SECONDS = 2.4

#: Loudness target (RMS per channel) and the peak ceiling, whichever binds
#: first. A music box left unsquashed has a crest factor around 17 dB, so in
#: practice the ceiling wins and the result lands near -17 dBFS RMS: a healthy
#: level for something that plays under a page rather than at it.
_TARGET_RMS = 0.15
_PEAK_CEILING = 0.95


# --------------------------------------------------------------------------
# the tune
# --------------------------------------------------------------------------

#: The chorus melody, as (note, beats). Four beats to the bar, sixteen bars.
_MELODY: tuple[tuple[str, float], ...] = (
    # 1  Jin-gle bells,
    ("E4", 1), ("E4", 1), ("E4", 2),
    # 2  jin-gle bells,
    ("E4", 1), ("E4", 1), ("E4", 2),
    # 3  jin-gle all the
    ("E4", 1), ("G4", 1), ("C4", 1.5), ("D4", 0.5),
    # 4  way!
    ("E4", 4),
    # 5  Oh what fun it
    ("F4", 1), ("F4", 1), ("F4", 1.5), ("F4", 0.5),
    # 6  is to ride in a
    ("F4", 1), ("E4", 1), ("E4", 1), ("E4", 0.5), ("E4", 0.5),
    # 7  one-horse o-pen
    ("D4", 1), ("D4", 1), ("E4", 1), ("D4", 1),
    # 8  sleigh!
    ("G4", 4),
    # 9  Jin-gle bells,
    ("E4", 1), ("E4", 1), ("E4", 2),
    # 10 jin-gle bells,
    ("E4", 1), ("E4", 1), ("E4", 2),
    # 11 jin-gle all the
    ("E4", 1), ("G4", 1), ("C4", 1.5), ("D4", 0.5),
    # 12 way!
    ("E4", 4),
    # 13 Oh what fun it
    ("F4", 1), ("F4", 1), ("F4", 1.5), ("F4", 0.5),
    # 14 is to ride in a
    ("F4", 1), ("E4", 1), ("E4", 1), ("E4", 0.5), ("E4", 0.5),
    # 15 one-horse o-pen
    ("G4", 1), ("G4", 1), ("F4", 1), ("D4", 1),
    # 16 sleigh!  (held, and its ring wraps round to bar 1)
    ("C4", 4),
)  # fmt: skip

#: One chord per bar. The D7 in bar 7 is the usual secondary dominant into the
#: G7 of bar 8; bar 15 is the G7 under "one-horse open" that sets up the
#: closing cadence.
_CHORDS: tuple[str, ...] = (
    "C", "C", "C", "C", "F", "C", "D7", "G7",
    "C", "C", "C", "C", "F", "C", "G7", "C",
)  # fmt: skip

#: Accompaniment: the chord arpeggiated upwards on beats 2, 3 and 4, in the
#: octave below the melody, so it fills the bar without fighting the tune.
_ARPEGGIO: dict[str, tuple[str, ...]] = {
    "C": ("G3", "C4", "E4"),
    "F": ("F3", "A3", "C4"),
    "G7": ("G3", "B3", "D4"),
    "D7": ("A3", "D4", "F#4"),
}

#: Bass: root on beat 1, fifth on beat 3. Nothing below G2 (98 Hz) -- a lower
#: fundamental is inaudible on a laptop speaker and only eats headroom, which is
#: a cheaper way to keep the bottom end clean than low-cutting it afterwards.
_BASS: dict[str, tuple[str, str]] = {
    "C": ("C3", "G2"),
    "F": ("F3", "C3"),
    "G7": ("G2", "D3"),
    "D7": ("D3", "A2"),
}

#: Sleigh bells, one velocity per eighth note of the bar: a shake with the
#: weight on the beats.
_BELL_PATTERN = (0.95, 0.40, 0.66, 0.40, 0.86, 0.40, 0.66, 0.46)

#: How present the bells are, per bar. They sit back for the "jingle bells"
#: bars and lean into the phrases, which is what keeps sixteen bars of eighth
#: notes from sounding like a drum machine.
_BELL_PRESENCE = (
    0.5, 0.55, 0.9, 0.85,
    1.0, 0.95, 1.0, 1.0,
    0.6, 0.65, 0.95, 0.9,
    1.0, 1.0, 1.0, 0.75,
)  # fmt: skip

#: Phrase dynamics, per bar.
_BAR_LEVEL = (
    0.84, 0.86, 0.92, 0.90,
    0.95, 0.92, 0.97, 1.00,
    0.86, 0.88, 0.93, 0.91,
    0.96, 0.94, 1.00, 0.98,
)  # fmt: skip

#: Bus gains. The lead carries the tune; everything else supports it.
_LEAD_GAIN = 1.00
_BASS_GAIN = 0.40
_ARP_GAIN = 0.27
_BELL_GAIN = 0.55

#: Pan weights for the accompaniment: 0.78 / 0.30 rather than hard left/right,
#: so it is spread but still coherent on headphones.
_PAN_NEAR = 0.78
_PAN_FAR = 0.30

#: Buses. Lead, bass and the final chord are centred; the arpeggio and the
#: bells are panned, and the reverb returns in both.
_CENTRE, _LEFT, _RIGHT = 0, 1, 2

assert sum(b for _, b in _MELODY) == _BARS * _BEATS_PER_BAR
assert len(_CHORDS) == len(_BAR_LEVEL) == len(_BELL_PRESENCE) == _BARS
assert set(_CHORDS) <= _ARPEGGIO.keys() <= _BASS.keys()


# --------------------------------------------------------------------------
# pitch
# --------------------------------------------------------------------------

_SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _hz(name: str) -> float:
    """Scientific pitch notation to frequency, A4 = 440 Hz."""
    accidentals = name[1:-1]
    step = _SEMITONE[name[0]] + accidentals.count("#") - accidentals.count("b")
    midi = step + 12 * (int(name[-1]) + 1)
    return 440.0 * 2.0 ** ((midi - 69) / 12.0)


# --------------------------------------------------------------------------
# voices
# --------------------------------------------------------------------------


class _Voice(NamedTuple):
    """A struck-note timbre.

    `warm` rings on; `bright` is the strike -- a fast-decaying stack that may
    include inharmonic partials, because a real struck bar is not perfectly
    harmonic. Partial ratios must be whole multiples of 1 / _TABLE_CYCLES so
    that the stack stays periodic over one wavetable.
    """

    warm: tuple[tuple[float, float], ...]
    bright: tuple[tuple[float, float], ...]
    warm_decay: float
    bright_decay: float
    bright_gain: float
    attack: float
    ring: float


#: Music box / celesta: strong fundamental, a clear octave, and a bright clank
#: (the 2.75 and 5.375 partials) that is gone inside 150 ms.
_LEAD_WARM = (
    (1, 1.0),
    (2, 0.34),
    (3, 0.15),
    (4, 0.07),
    (5, 0.035),
    (6, 0.02),
    (8, 0.01),
)
_LEAD_BRIGHT = (
    (2, 0.30),
    (2.75, 0.12),
    (3, 0.34),
    (4, 0.30),
    (5, 0.20),
    (5.375, 0.07),
    (6, 0.16),
    (8, 0.10),
    (10, 0.06),
)
#: Short notes stop being rendered early -- the next note masks their tail
#: anyway -- but the held note at the end of each phrase rings until it is 54 dB
#: down, so the melody never leaves a hole where the tune is still singing.
_LEAD = _Voice(
    warm=_LEAD_WARM,
    bright=_LEAD_BRIGHT,
    warm_decay=3.4,
    bright_decay=13.0,
    bright_gain=0.72,
    attack=0.003,
    ring=0.80,
)
_LEAD_HELD = _LEAD._replace(ring=1.60)

#: Accompaniment: the same instrument with the lid half shut. Fewer partials
#: and a quicker decay, so three notes a bar never muddy the middle.
_ARP_VOICE = _Voice(
    warm=((1, 1.0), (2, 0.22), (3, 0.08), (4, 0.03)),
    bright=((2, 0.22), (3, 0.18), (4, 0.12), (6, 0.05)),
    warm_decay=5.5,
    bright_decay=18.0,
    bright_gain=0.30,
    attack=0.004,
    ring=0.50,
)

#: The far side of a panned arpeggio note: the same note, cut short. Stereo
#: position is decided by the attack, so the far channel only has to be there
#: long enough to place the note -- after which the image folds to the near
#: side and nobody notices, least of all the mixing budget.
_ARP_FAR = _ARP_VOICE._replace(ring=0.26)

#: Bass: felt-plucked, with a second harmonic strong enough to carry the pitch
#: on a speaker that cannot reproduce the fundamental.
_BASS_VOICE = _Voice(
    warm=((1, 1.0), (2, 0.38), (3, 0.11), (4, 0.04)),
    bright=((2, 0.30), (3, 0.20), (4, 0.10)),
    warm_decay=4.0,
    bright_decay=11.0,
    bright_gain=0.22,
    attack=0.008,
    ring=0.62,
)

#: The final chord: the same bars struck softly and left to ring for the whole
#: tail, which then wraps round and carries the opening bar.
_SUSTAIN = _Voice(
    warm=((1, 1.0), (2, 0.28), (3, 0.10), (4, 0.04), (6, 0.015)),
    bright=((2, 0.20), (3, 0.16), (4, 0.10), (6, 0.04)),
    warm_decay=1.0,
    bright_decay=9.0,
    bright_gain=0.26,
    attack=0.020,
    ring=_TAIL_SECONDS,
)

#: Two tunings per pitch, five cents apart, alternated so that a repeated note
#: is never the same buffer twice.
_VARIANT_CENTS = (2.5, -2.5)

#: Cycles of the fundamental held in one wavetable. Eight lets the table's
#: pitch be rounded to a whole number of samples to within about a cent, and
#: lets partial ratios be inharmonic in steps of an eighth.
_TABLE_CYCLES = 8


# --------------------------------------------------------------------------
# synthesis
# --------------------------------------------------------------------------

_ENVELOPES: dict[tuple[float, float, float, float], list[float]] = {}
_TABLES: dict[tuple[float, tuple[tuple[float, float], ...]], list[float]] = {}
_NOTES: dict[tuple["_Voice", str, int], list[float]] = {}


def _envelope(ring: float, decay: float, attack: float, peak: float) -> list[float]:
    """Raised-cosine attack, exponential decay, short fade at the end.

    The fade earns its keep twice over: it keeps a truncated tail from stepping
    to zero (a click), and ``env[0] == 0.0`` exactly, which is what makes the
    loop seam continuous -- the wrapped-around tail meets a note that starts
    from silence.
    """
    key = (ring, decay, attack, peak)
    cached = _ENVELOPES.get(key)
    if cached is not None:
        return cached

    total = int(SAMPLE_RATE * ring)
    step = math.exp(-decay / SAMPLE_RATE)
    env = [0.0] * total
    level = peak
    for i in range(total):
        env[i] = level
        level *= step

    rise = max(2, int(SAMPLE_RATE * attack))
    for i in range(rise):
        env[i] *= 0.5 - 0.5 * math.cos(math.pi * i / rise)
    fall = max(2, int(SAMPLE_RATE * 0.12))
    for i in range(fall):
        env[total - fall + i] *= 0.5 + 0.5 * math.cos(math.pi * i / fall)

    _ENVELOPES[key] = env
    return env


def _wavetable(
    frequency: float, partials: tuple[tuple[float, float], ...]
) -> list[float]:
    """Exactly ``_TABLE_CYCLES`` cycles of a partial stack, peak-normalised.

    Because the chunk holds a whole number of cycles of every partial it tiles
    seamlessly, which is the whole trick: a note is then a tiled list times an
    envelope rather than an oscillator loop.
    """
    key = (frequency, partials)
    cached = _TABLES.get(key)
    if cached is not None:
        return cached

    length = max(16, round(_TABLE_CYCLES * SAMPLE_RATE / frequency))
    table = [0.0] * length
    for index, (ratio, amp) in enumerate(partials):
        cycles = round(ratio * _TABLE_CYCLES)
        if cycles * SAMPLE_RATE / length > SAMPLE_RATE * 0.45:
            continue  # close to Nyquist: would alias into mush
        omega = 2.0 * math.pi * cycles / length
        # Stagger the partial phases (a golden-ratio hop) instead of starting
        # them all at zero: identical spectrum, far lower crest factor, so the
        # headroom goes into loudness instead of into one spike per cycle.
        phase = 2.0 * math.pi * ((index * 0.6180339887498949) % 1.0)
        for i in range(length):
            table[i] += amp * math.sin(omega * i + phase)

    peak = max(max(table), -min(table)) or 1.0
    table = [value / peak for value in table]
    _TABLES[key] = table
    return table


def _note(voice: _Voice, name: str, variant: int) -> list[float]:
    """One struck note at roughly unit peak, memoised per pitch and tuning."""
    key = (voice, name, variant)
    cached = _NOTES.get(key)
    if cached is not None:
        return cached

    frequency = _hz(name) * 2.0 ** (_VARIANT_CENTS[variant] / 1200.0)
    # Fold the layer balance into the (shared, cached) envelopes so that the
    # per-sample comprehension below is two multiplies and an add.
    norm = 1.0 / (1.0 + voice.bright_gain)
    warm = _envelope(voice.ring, voice.warm_decay, voice.attack, norm)
    bright = _envelope(
        voice.ring, voice.bright_decay, voice.attack, norm * voice.bright_gain
    )
    warm_table = _wavetable(frequency, voice.warm)
    bright_table = _wavetable(frequency, voice.bright)

    total = len(warm)
    warm_wave = warm_table * (total // len(warm_table) + 1)
    bright_wave = bright_table * (total // len(bright_table) + 1)
    note = [
        we * wv + be * bv
        for we, wv, be, bv in zip(warm, warm_wave, bright, bright_wave)
    ]

    _NOTES[key] = note
    return note


#: Sleigh bells: five jingles' worth of resonance, as (Hz, bandwidth, level).
_BELL_MODES = (
    (2180.0, 42.0, 0.85),
    (2940.0, 55.0, 0.80),
    (3710.0, 64.0, 0.75),
    (4620.0, 80.0, 0.62),
    (5570.0, 96.0, 0.50),
    (6900.0, 125.0, 0.34),
    (8300.0, 160.0, 0.20),
)


def _sleigh_bell(seed: int) -> list[float]:
    """A noise burst through a bank of two-pole resonators.

    Cheap, and a very good likeness: a sleigh bell really is a scrap of metal
    rattling inside a shell, which is noise plus a handful of modes.
    """
    rng = random.Random(seed)
    total = int(0.14 * SAMPLE_RATE)
    burst = 0.004 * SAMPLE_RATE
    excite = [rng.uniform(-1.0, 1.0) * math.exp(-i / burst) for i in range(total)]

    out = [0.0] * total
    for frequency, bandwidth, level in _BELL_MODES:
        radius = math.exp(-math.pi * bandwidth / SAMPLE_RATE)
        theta = 2.0 * math.pi * frequency * rng.uniform(0.97, 1.03) / SAMPLE_RATE
        feed_1 = 2.0 * radius * math.cos(theta)
        feed_2 = -radius * radius
        gain = level * (1.0 - radius)
        back_1 = back_2 = 0.0
        for i in range(total):
            value = gain * excite[i] + feed_1 * back_1 + feed_2 * back_2
            back_2 = back_1
            back_1 = value
            out[i] += value

    fade = int(0.012 * SAMPLE_RATE)
    for i in range(fade):
        out[total - fade + i] *= 0.5 + 0.5 * math.cos(math.pi * i / fade)
    peak = max(max(out), -min(out)) or 1.0
    return [value / peak for value in out]


# --------------------------------------------------------------------------
# the performance
# --------------------------------------------------------------------------


class _Event(NamedTuple):
    """One note, on one bus, at one sample position and gain."""

    bus: int
    start: int
    gain: float
    note: list[float]


def _perform() -> list[_Event]:
    """Lay the chorus out as a list of notes to mix.

    Timing, velocity and tuning are jittered from a fixed seed: enough to stop
    it sounding like a sequencer, reproducible enough that the rendered bytes
    are identical on every run.
    """
    rng = random.Random(20251225)
    nudge = 0.007 * SAMPLE_RATE  # +/- 7 ms of human timing, in samples
    events: list[_Event] = []

    def place(beat: float) -> int:
        return max(0, round(beat * _BEAT_SAMPLES + rng.uniform(-nudge, nudge)))

    # --- lead ------------------------------------------------------------
    beat = 0.0
    for name, beats in _MELODY:
        bar = int(beat // _BEATS_PER_BAR)
        level = _BAR_LEVEL[bar] * (1.0 if float(beat).is_integer() else 0.86)
        level *= rng.uniform(0.93, 1.07)
        if bar == _BARS - 1:
            voice = _SUSTAIN
        elif beats >= 3:
            voice = _LEAD_HELD
        else:
            voice = _LEAD
        note = _note(voice, name, rng.randrange(2))
        events.append(_Event(_CENTRE, place(beat), _LEAD_GAIN * level, note))
        beat += beats

    # --- bass ------------------------------------------------------------
    for bar, chord in enumerate(_CHORDS):
        base = bar * _BEATS_PER_BAR
        level = _BASS_GAIN * _BAR_LEVEL[bar]
        if bar == _BARS - 1:
            note = _note(_SUSTAIN, _BASS[chord][0], 0)
            events.append(_Event(_CENTRE, place(base), level * 1.1, note))
            continue
        for offset, name in zip((0.0, 2.0), _BASS[chord]):
            note = _note(_BASS_VOICE, name, rng.randrange(2))
            weight = 1.0 if offset == 0.0 else 0.82
            gain = level * weight * rng.uniform(0.95, 1.05)
            events.append(_Event(_CENTRE, place(base + offset), gain, note))

    # --- arpeggio --------------------------------------------------------
    for bar, chord in enumerate(_CHORDS):
        base = bar * _BEATS_PER_BAR
        level = _ARP_GAIN * _BAR_LEVEL[bar]
        if bar == _BARS - 1:
            # Final bar: the whole triad at once, centred, left to ring.
            start = place(base)
            for index, name in enumerate(_ARPEGGIO[chord]):
                note = _note(_SUSTAIN, name, index % 2)
                events.append(_Event(_CENTRE, start, level * 1.15, note))
            continue
        for index, name in enumerate(_ARPEGGIO[chord]):
            tuning = (bar + index) % 2
            start = place(base + 1.0 + index)
            gain = level * rng.uniform(0.88, 1.06) * (1.0 - 0.06 * index)
            near, far = (_LEFT, _RIGHT) if tuning else (_RIGHT, _LEFT)
            events.append(
                _Event(near, start, gain * _PAN_NEAR, _note(_ARP_VOICE, name, tuning))
            )
            events.append(
                _Event(far, start, gain * _PAN_FAR, _note(_ARP_FAR, name, tuning))
            )

    # --- sleigh bells ----------------------------------------------------
    bells = [_sleigh_bell(seed) for seed in (11, 23, 37, 53)]
    for bar in range(_BARS):
        base = bar * _BEATS_PER_BAR
        presence = _BELL_PRESENCE[bar] * _BAR_LEVEL[bar]
        for eighth, weight in enumerate(_BELL_PATTERN):
            gain = _BELL_GAIN * presence * weight * rng.uniform(0.85, 1.15)
            if bar == _BARS - 1:
                # A shake that grows into the loop point, so coming back round
                # to bar 1 sounds intended rather than abrupt.
                gain *= 0.55 + 0.11 * eighth
            start = place(base + eighth * 0.5)
            # The accent alternates sides bar by bar (so the two channels stay
            # level), and the far side gets a *different* bell: two shells
            # rattling, which is wide without being a hard pan.
            pick = rng.randrange(len(bells))
            near, far = (_LEFT, _RIGHT) if (bar + eighth) % 2 else (_RIGHT, _LEFT)
            events.append(_Event(near, start, gain * 0.85, bells[pick]))
            events.append(_Event(far, start, gain * 0.33, bells[pick - 2]))

    return events


# --------------------------------------------------------------------------
# mixing
# --------------------------------------------------------------------------


def _mix(bus: list[float], note: list[float], start: int, gain: float) -> None:
    """Add one note into a bus at `start`, scaled by `gain`."""
    end = start + len(note)
    if end > len(bus):
        end = len(bus)
        note = note[: end - start]
    bus[start:end] = [had + gain * new for had, new in zip(bus[start:end], note)]


def _fold(bus: list[float], length: int) -> None:
    """Wrap everything past the loop point back onto the start.

    This is what makes the loop seamless rather than crossfaded: a note that
    rings past the end carries on over the opening bar, exactly as it would on
    the second time round. The result is periodic by construction, and because
    every note starts from silence there is no step at the seam either.
    """
    over = len(bus) - length
    if over > 0:
        bus[0:over] = list(map(add, bus[0:over], bus[length:]))
        del bus[length:]


def _render_bus(which: int, events: list[_Event], padded: int) -> array.array:
    """Mix one bus, wrap its tail, and hand it back as a compact array.

    One bus at a time, because a Python list of floats is the fastest thing to
    mix into but costs twenty bytes a sample more than ``array('d')``.
    """
    bus = [0.0] * padded
    for bus_index, start, gain, note in events:
        if bus_index == which:
            _mix(bus, note, start, gain)
    _fold(bus, _LOOP_SAMPLES)
    return array.array("d", bus)


# --------------------------------------------------------------------------
# room
# --------------------------------------------------------------------------

#: Parallel feedback combs (Schroeder), at a quarter of the sample rate. The
#: delays are coprime so the tail never settles on one pitch, and land at a
#: plausible 30-45 ms for a first reflection; the gains give an RT60 of about a
#: second, which is what fills the gaps between phrases.
_COMBS = ((163, 0.815), (211, 0.768), (251, 0.731))

#: Tail level, relative to the RMS of what is sent to it.
_WET_LEVEL = 0.11
_WET_OFFSET = 97  # ~18 ms of decorrelation between the two channels
_DECIMATE = 4


def _reverb(buses: list[array.array]) -> tuple[array.array, array.array]:
    """A dark stereo tail for the whole mix, computed at SAMPLE_RATE // 4.

    A reverb return is diffuse and quiet, so a quarter of the bandwidth is
    plenty and a quarter of the samples is a quarter of the work. Summing two
    sub-phases two samples apart is a two-tap decimation filter with its null
    exactly at the new Nyquist: effectively free, and enough anti-aliasing for
    something sitting 15 dB down.
    """
    centre, left, right = buses
    send = list(map(add, centre[0::_DECIMATE], centre[2::_DECIMATE]))
    send = list(map(add, send, left[0::_DECIMATE]))
    send = list(map(add, send, right[0::_DECIMATE]))

    # Run the network a second past the end -- by which point the tail is
    # 60 dB down -- and wrap that back, so the reverb is as periodic as the
    # dry mix and the seam stays silent.
    length = len(send)
    excite = send + send[: SAMPLE_RATE // _DECIMATE]
    tail: list[float] | None = None
    for delay, feedback in _COMBS:
        comb = list(excite)
        for i in range(delay, len(comb)):
            comb[i] += feedback * comb[i - delay]
        tail = comb if tail is None else list(map(add, tail, comb))
    assert tail is not None
    # Every comb passes the dry signal straight through; take those copies
    # back out. The dry mix is already in the channels, and a delayed copy of
    # it in one channel only would comb-filter the whole thing -- which is
    # audible as a hollow, lopsided mix rather than as a room.
    direct = float(-len(_COMBS))
    tail = list(map(add, tail, map(direct.__mul__, excite)))
    _fold(tail, length)

    # Set the tail by RMS against the send, not by peak: a diffuse tail has a
    # much lower crest factor than the mix feeding it, so peak-matching would
    # drown the music.
    dry = math.sumprod(send, send) or 1.0
    wet = math.sumprod(tail, tail) or 1.0
    scale = _WET_LEVEL * math.sqrt(dry / wet)
    quiet = array.array("d", [value * scale for value in tail])
    shifted = quiet[_WET_OFFSET:] + quiet[:_WET_OFFSET]

    returns = []
    for source in (quiet, shifted):
        full = array.array("d", bytes(8 * _LOOP_SAMPLES))
        for phase in range(_DECIMATE):
            full[phase::_DECIMATE] = source
        returns.append(full)
    return returns[0], returns[1]


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------


def _render_wav() -> bytes:
    """Synthesise the loop and wrap it in a RIFF header."""
    events = _perform()
    padded = _LOOP_SAMPLES + int(SAMPLE_RATE * _TAIL_SECONDS)
    buses = [_render_bus(which, events, padded) for which in (_CENTRE, _LEFT, _RIGHT)]
    events.clear()
    _NOTES.clear()
    _TABLES.clear()
    _ENVELOPES.clear()

    centre, left, right = buses
    wet_left, wet_right = _reverb(buses)
    channels = [
        array.array("d", map(add, map(add, centre, side), wet))
        for side, wet in ((left, wet_left), (right, wet_right))
    ]
    del buses, centre, left, right, wet_left, wet_right

    peak = max(max(max(c), -min(c)) for c in channels) or 1.0
    # Mean square from every eighth sample: an unbiased estimate, and eight
    # times less work than metering all 1.2 million of them.
    thinned = [c[::8] for c in channels]
    power = sum(math.sumprod(t, t) for t in thinned) / sum(len(t) for t in thinned)
    rms = math.sqrt(power) or 1.0
    # Loudness first, with the peak as a hard ceiling. No soft clipping: a
    # music box has a high crest factor by nature, there is no need to squash
    # its attacks, and a clipped bell is instantly audible.
    scale = min(_TARGET_RMS / rms, _PEAK_CEILING / peak) * 32767.0

    frames = array.array("h", bytes(SAMPLE_WIDTH * CHANNELS * _LOOP_SAMPLES))
    for index, channel in enumerate(channels):
        frames[index::CHANNELS] = array.array(
            "h", map(int, map(scale.__mul__, channel))
        )
    if sys.byteorder != "little":  # pragma: no cover - WAV is little-endian
        frames.byteswap()

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(CHANNELS)
        handle.setsampwidth(SAMPLE_WIDTH)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(frames.tobytes())
    return buffer.getvalue()


def get_wav() -> bytes:
    """The rendered loop: synthesised on the first call, cached after that.

    Also published as the module attribute ``WAV_BYTES`` (see ``__getattr__``
    below), which is what the route serves.
    """
    wav = globals().get("WAV_BYTES")
    if wav is None:
        wav = _render_wav()
        globals()["WAV_BYTES"] = wav
    return wav


#: The rendered loop. Declared here for type checkers but deliberately not
#: assigned: it is produced by ``get_wav()`` on first attribute access and then
#: cached in the module globals, so that importing this module is free.
WAV_BYTES: bytes


def __getattr__(name: str) -> bytes:
    """PEP 562 hook: ``music.WAV_BYTES`` renders the loop on first access."""
    if name == "WAV_BYTES":
        return get_wav()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
